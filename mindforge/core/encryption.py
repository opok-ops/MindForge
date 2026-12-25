"""
MindForge 加密引擎
AES-256-GCM + 版本化密钥派生（v6.3.1 起默认 scrypt，内存难解抗 GPU 暴力破解；
PBKDF2-SHA256 保留用于解密历史密钥文件与密文）
"""

import os
import hashlib
import hmac
import json
import base64
import logging
import threading  # v5.4.7 修复 H-4：全局引擎初始化线程安全
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Callable
from dataclasses import dataclass

# 懒加载 cryptography：避免 CLI 启动时导入耗时（低配电脑 300ms+）
_CRYPTO_MODULE = None

def _get_crypto():
    global _CRYPTO_MODULE
    if _CRYPTO_MODULE is None:
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
            from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
            from cryptography.hazmat.primitives import hashes
            # v6.3.1: 增加 Scrypt（第 4 位）；下标解包保持向后兼容
            _CRYPTO_MODULE = (AESGCM, PBKDF2HMAC, hashes, Scrypt)
        except ImportError:
            _CRYPTO_MODULE = False
    return _CRYPTO_MODULE


# =============================================================================
# KDF 参数版本化
# =============================================================================
# 当前推荐的 PBKDF2 迭代次数（OWASP 2023 推荐：SHA-256 至少 600,000）
# v6.3.1 起仅用于解密历史密钥文件；新密钥文件默认 scrypt
PBKDF2_ITERATIONS_CURRENT = 600_000

# 历史最低迭代次数（v5.5.10 及之前使用 60,000）
# 用于解密旧数据时的向后兼容，不作为新加密的默认值
PBKDF2_ITERATIONS_LEGACY = 60_000

# v6.3.1: 当前默认 KDF —— scrypt（内存难解，抗 GPU/ASIC 并行暴力破解）
# N=2^16, r=8, p=1 → 64 MiB 内存墙，实测约 0.3s/次派生（单次启动开销）
SCRYPT_N_CURRENT = 65_536
SCRYPT_R_CURRENT = 8
SCRYPT_P_CURRENT = 1
# v6.5.6：KDF 成本下限（防降级攻击，见 KDFParams.from_dict）
_KDF_MIN_SCRYPT_N = 4096
# v6.6.2：KDF 成本上限（防资源耗尽 DoS，见 KDFParams.from_dict）——
# 密钥文件/密文头是外部可篡改输入，调大成本可造成每次解密内存/CPU DoS
_KDF_MAX_SCRYPT_N = 2 ** 22            # n 上限（r=1 时内存墙 512 MiB）
_KDF_ALLOWED_SCRYPT_R = (1, 8)         # r 白名单：8=当前默认；1=历史兼容位
# v6.9.20：内存墙改为 128·N·r 乘积累加封顶（1 GiB）——此前 N 与 r 独立
# 放开（N≤2^22、r≤8），最坏组合 128·2^22·8 = 4 GiB 可达，乘积封顶后
# 无论 N/r 怎么组合，单次派生内存上限恒为 1 GiB。现有全部真实数据
# （默认 N=2^16, r=8 = 64 MiB；历史 60k/600k PBKDF2）均远低于上限。
_KDF_MAX_SCRYPT_MEM_BYTES = 1 << 30    # 128·N·r ≤ 1 GiB
_KDF_MAX_SCRYPT_P = 8                  # p 上限：防并行/内存放大 DoS
_KDF_MAX_PBKDF2_ITERATIONS = 2 ** 21   # PBKDF2 迭代上限：防 CPU DoS

# 密钥文件格式版本（v6.3 = scrypt 默认；5.6 = PBKDF2 版本化；更早 = legacy）
KEY_FILE_VERSION = "6.3"

# KDF 算法标识
KDF_ALGORITHM = "PBKDF2-SHA256"  # 历史标识，保留供兼容路径与旧数据描述
KDF_ALGORITHM_LEGACY = "PBKDF2-SHA256"
KDF_ALGORITHM_CURRENT = "scrypt"

# 密钥验证令牌（用于验证密码是否正确，而无需解密实际数据）
_KEY_VERIFY_TOKEN = "MindForge-Key-Verify-v1"


@dataclass
class KDFParams:
    """KDF 参数集合，用于版本化密钥派生

    存储在密钥文件和密文头中，确保解密时使用与加密时相同的参数，
    从而支持 KDF 参数的平滑升级（60k → 600k PBKDF2 → v6.3.1 scrypt）。

    algorithm 为 "scrypt" 时：iterations 字段承载 N（信息性，便于旧读端识别成本量级），
    n / r / p 为实际派生参数；algorithm 为 "PBKDF2-SHA256" 时仅使用 iterations。
    """
    algorithm: str = KDF_ALGORITHM_CURRENT
    iterations: int = SCRYPT_N_CURRENT
    salt_length: int = 16
    n: int = SCRYPT_N_CURRENT
    r: int = SCRYPT_R_CURRENT
    p: int = SCRYPT_P_CURRENT

    def to_dict(self) -> dict:
        result = {
            "algorithm": self.algorithm,
            "iterations": self.iterations,
            "salt_length": self.salt_length,
        }
        if self.algorithm == KDF_ALGORITHM_CURRENT:
            result["n"] = self.n
            result["r"] = self.r
            result["p"] = self.p
        return result

    @classmethod
    def from_dict(cls, data: dict) -> "KDFParams":
        """从字典构造，缺失字段用安全默认值

        向后兼容：旧密钥文件可能只有 "iterations" 字段，没有 "algorithm" 等，
        此时按 PBKDF2 处理（历史上唯一的选择）。
        v6.3.1: algorithm == "scrypt" 时读取 n / r / p。
        v6.6.2（C5 反降级补全）：
        - int() 解析失败统一转 SecurityError（此前裸抛 ValueError/TypeError）；
        - 未知 algorithm 拒绝（此前任意标签都走 PBKDF2 语义；缺 algorithm
          仍按 PBKDF2 向后兼容）；
        - scrypt r 白名单 {1, 8}（r 参与派生，自由篡改既改变派生结果又坍缩
          内存墙）、p ∈ [1, 8]；
        - 成本上限：scrypt n ≤ 2^22、PBKDF2 iterations ≤ 2^21（防内存/CPU DoS）；
        - scrypt 缺 n 直接 SecurityError（此前落到 iterations=60000 的 PBKDF2
          语义，报出与 KDF 无关的派生错误）；n 必须为 2 的幂（scrypt 硬性
          要求，提前给出明确报错）。
        合法既有密钥文件（scrypt n=65536,r=8,p=1 与 PBKDF2 600000/60000）
        照常通过。
        """
        if not isinstance(data, dict):
            raise SecurityError("KDF 参数必须是 dict，疑似篡改，已拒绝")
        try:
            algorithm = data.get("algorithm", KDF_ALGORITHM_LEGACY)
            iterations = int(data.get("iterations", PBKDF2_ITERATIONS_LEGACY))
            salt_length = int(data.get("salt_length", 16))
        except (TypeError, ValueError) as exc:
            raise SecurityError(
                f"KDF 参数字段类型非法（algorithm/iterations/salt_length 解析"
                f"失败：{exc}），疑似篡改，已拒绝") from exc

        # v6.6.2：未知 algorithm 拒绝——防止 scrypt 参数被当 PBKDF2 读取
        # 或任意标签走错派生分支
        if algorithm not in (KDF_ALGORITHM_CURRENT, KDF_ALGORITHM_LEGACY):
            raise SecurityError(
                f"未知 KDF 算法（{algorithm!r}），疑似篡改，已拒绝")

        if algorithm == KDF_ALGORITHM_CURRENT:
            if "n" not in data:
                # v6.6.2：scrypt 参数缺 n 直接拒绝（此前落到 iterations
                # 承载的 PBKDF2 语义，参数错乱且报错混乱）
                raise SecurityError(
                    "scrypt KDF 参数缺少 n 字段，密钥文件/密文头疑似损坏，已拒绝")
            try:
                n = int(data["n"])
                r = int(data.get("r", SCRYPT_R_CURRENT))
                p = int(data.get("p", SCRYPT_P_CURRENT))
            except (TypeError, ValueError) as exc:
                raise SecurityError(
                    f"scrypt KDF 参数字段类型非法（n/r/p 解析失败：{exc}），"
                    f"疑似篡改，已拒绝") from exc
            # v6.5.6 安全修复：KDF 成本下限（防降级攻击）——密钥文件/密文头
            # 是外部可篡改输入，攻击者把参数改小（如 iterations=100 或
            # scrypt n=1024）可使暴力破解成本骤降。from_dict 是唯一入口，
            # 此处强制下限：PBKDF2 ≥ 60k（legacy 下限）、scrypt n ≥ 4096。
            # 真实历史数据全部满足（60k/600k/2^16），不影响兼容读取。
            if n < _KDF_MIN_SCRYPT_N:
                raise SecurityError(
                    f"KDF 参数低于安全下限（scrypt n={data.get('n')} < "
                    f"{_KDF_MIN_SCRYPT_N}），疑似降级攻击，已拒绝")
            # v6.6.2：成本上限（防内存/CPU DoS）
            if n > _KDF_MAX_SCRYPT_N:
                raise SecurityError(
                    f"KDF 参数超过安全上限（scrypt n={n} > "
                    f"{_KDF_MAX_SCRYPT_N}），疑似资源耗尽攻击，已拒绝")
            # v6.6.2：n 必须为 2 的幂（scrypt 硬性要求，提前明确报错）
            if n <= 0 or (n & (n - 1)) != 0:
                raise SecurityError(
                    f"scrypt n={n} 不是 2 的幂，KDF 参数非法，已拒绝")
            # v6.6.2：r 白名单 / p 范围——r、p 参与派生，篡改既降级又让
            # 原密文不可解（狩猎报告 C5 实测）
            if r not in _KDF_ALLOWED_SCRYPT_R:
                raise SecurityError(
                    f"scrypt r={r} 不在允许集合 {_KDF_ALLOWED_SCRYPT_R} 中，"
                    f"疑似降级/篡改，已拒绝")
            if p < 1 or p > _KDF_MAX_SCRYPT_P:
                raise SecurityError(
                    f"scrypt p={p} 超出允许范围 [1, {_KDF_MAX_SCRYPT_P}]，"
                    f"疑似篡改，已拒绝")
            # v6.9.20：128·N·r 乘积封顶（内存墙 1 GiB）——N 与 r 单独
            # 合法但组合超标（如 N=2^22 + r=8 = 4 GiB）同样拒绝
            if 128 * n * r > _KDF_MAX_SCRYPT_MEM_BYTES:
                raise SecurityError(
                    f"scrypt 128·N·r={128 * n * r} 超过内存墙上限 "
                    f"{_KDF_MAX_SCRYPT_MEM_BYTES} 字节（1 GiB），"
                    f"疑似内存耗尽攻击，已拒绝")
            # scrypt：iterations 承载 N（信息性）；实际派生用 n/r/p
            return cls(
                algorithm=algorithm,
                iterations=n,
                salt_length=salt_length,
                n=n,
                r=r,
                p=p,
            )
        # PBKDF2（含 legacy 缺 algorithm 的向后兼容路径）
        if iterations < PBKDF2_ITERATIONS_LEGACY:
            raise SecurityError(
                f"KDF 参数低于安全下限（PBKDF2 iterations={iterations} < "
                f"{PBKDF2_ITERATIONS_LEGACY}），疑似降级攻击，已拒绝")
        # v6.6.2：成本上限（防 CPU DoS）
        if iterations > _KDF_MAX_PBKDF2_ITERATIONS:
            raise SecurityError(
                f"KDF 参数超过安全上限（PBKDF2 iterations={iterations} > "
                f"{_KDF_MAX_PBKDF2_ITERATIONS}），疑似资源耗尽攻击，已拒绝")
        return cls(
            algorithm=algorithm,
            iterations=iterations,
            salt_length=salt_length,
            n=SCRYPT_N_CURRENT,
            r=SCRYPT_R_CURRENT,
            p=SCRYPT_P_CURRENT,
        )


def _derive_key(password: str, salt: bytes, params: KDFParams) -> bytes:
    """按 KDF 参数分派密钥派生算法（v6.3.1）

    - algorithm == "scrypt": Scrypt(N=params.n, r=params.r, p=params.p)，内存难解
    - 其余（含 "PBKDF2-SHA256"）: PBKDF2-HMAC-SHA256(iterations)

    统一在此分派，派生失败抛 SecurityError（不泄露具体参数给调用方日志）。
    """
    crypto = _get_crypto()
    if not crypto:
        # P1-008: 移除 fallback，cryptography 缺失时直接拒绝
        raise SecurityError(
            "cryptography library is required for encryption. "
            "Install with: pip install cryptography"
        )
    try:
        if params.algorithm == KDF_ALGORITHM_CURRENT:
            _, _, _, Scrypt = crypto
            kdf = Scrypt(
                salt=salt,
                length=32,
                n=params.n,
                r=params.r,
                p=params.p,
            )
        else:
            _, PBKDF2HMAC, hashes, _ = crypto
            kdf = PBKDF2HMAC(
                algorithm=hashes.SHA256(),
                length=32,
                salt=salt,
                iterations=params.iterations,
            )
        return kdf.derive(password.encode("utf-8"))
    except SecurityError:
        raise
    except Exception as exc:  # 参数非法 / OpenSSL 资源不足等
        raise SecurityError(f"密钥派生失败（KDF 参数非法或资源不足）：{exc}") from exc


class SecurityError(Exception):
    """安全相关异常"""
    pass


# v6.6.2（C7）：密文算法白名单——algorithm 标签只认 AES-256-GCM，
# 任何其他标签（含未来格式占位，如 "AES-256-GCM-v9-future"）一律拒绝，
# 防止算法标识语义漂移静默接受未知密文格式
_BLOB_ALLOWED_ALGORITHMS = ("AES-256-GCM",)


@dataclass
class EncryptedBlob:
    """加密数据块

    v5.6.0: 新增 kdf_params 字段，实现密文级 KDF 参数版本化。
    向后兼容：from_dict 时若缺 kdf_params 则假定为 legacy 参数。
    """
    ciphertext: bytes
    nonce: bytes
    salt: bytes
    tag: Optional[bytes] = None
    algorithm: str = "AES-256-GCM"  # 加密算法标识
    kdf_params: Optional[KDFParams] = None  # v5.6.0: 密文级 KDF 参数

    def to_dict(self) -> dict:
        result: dict[str, Any] = {
            "ciphertext": base64.b64encode(self.ciphertext).decode(),
            "nonce": base64.b64encode(self.nonce).decode(),
            "salt": base64.b64encode(self.salt).decode(),
            "tag": base64.b64encode(self.tag).decode() if self.tag else None,
            "algorithm": self.algorithm,
        }
        if self.kdf_params:
            result["kdf_params"] = self.kdf_params.to_dict()
        return result

    @classmethod
    def from_dict(cls, data: dict) -> "EncryptedBlob":
        """从字典构造（v6.6.2/C7 鲁棒性加固）

        - 缺 ciphertext/nonce/salt 字段、坏 base64 统一包装为 SecurityError
          （此前裸抛 KeyError/binascii.Error，调用方收到原始 traceback）；
        - algorithm 非 AES-256-GCM 白名单一律拒绝（此前任意标签静默接受，
          且 algorithm 不参与 AAD，未来换算法时无任何拦载点）。
        to_dict/from_dict 往返与既有密文格式不变。
        """
        if not isinstance(data, dict):
            raise SecurityError("EncryptedBlob 数据必须是 dict，疑似损坏")
        for field in ("ciphertext", "nonce", "salt"):
            if field not in data or data[field] is None:
                raise SecurityError(
                    f"EncryptedBlob 缺少 {field} 字段，密文疑似损坏，已拒绝")
        algorithm = data.get("algorithm", "AES-256-GCM")
        if algorithm not in _BLOB_ALLOWED_ALGORITHMS:
            raise SecurityError(
                f"未知加密算法标识（{algorithm!r}），疑似篡改/格式漂移，已拒绝")
        try:
            ciphertext = base64.b64decode(data["ciphertext"])
            nonce = base64.b64decode(data["nonce"])
            salt = base64.b64decode(data["salt"])
            tag = base64.b64decode(data["tag"]) if data.get("tag") else None
        except Exception as exc:
            raise SecurityError(
                f"EncryptedBlob base64 解码失败，密文疑似损坏：{exc}") from exc
        kdf_params = None
        if "kdf_params" in data and data["kdf_params"]:
            kdf_params = KDFParams.from_dict(data["kdf_params"])
        return cls(
            ciphertext=ciphertext,
            nonce=nonce,
            salt=salt,
            tag=tag,
            algorithm=algorithm,
            kdf_params=kdf_params,
        )


class EncryptionEngine:
    """加密引擎"""

    def __init__(self, key: bytes, kdf_params: Optional[KDFParams] = None):
        self._key = key
        self._kdf_params = kdf_params  # v5.6.0: 记录派生此密钥所用的 KDF 参数
        crypto = _get_crypto()
        if not crypto:
            # P1-008: 移除 HMAC-XOR fallback，cryptography 缺失时直接拒绝初始化
            raise SecurityError(
                "cryptography library is required for encryption. "
                "Install with: pip install cryptography"
            )
        AESGCM = crypto[0]
        self._aesgcm = AESGCM(key)

    @property
    def kdf_params(self) -> Optional[KDFParams]:
        """派生此密钥所用的 KDF 参数（只读）"""
        return self._kdf_params

    @classmethod
    def from_password(
        cls,
        password: str,
        salt: Optional[bytes] = None,
        iterations: Optional[int] = None,
        kdf_params: Optional["KDFParams"] = None,
    ) -> Tuple["EncryptionEngine", bytes]:
        """从密码派生密钥

        Args:
            password: 用户密码
            salt: 盐值，为 None 时随机生成
            iterations: PBKDF2 迭代次数。传 None 且未传 kdf_params 时
                使用当前默认 KDF（v6.3.1 起 scrypt）；传具体值则强制 PBKDF2
                路径（历史密钥文件/密文解密用）
            kdf_params: 完整 KDF 参数（优先级最高），按其 algorithm 分派派生算法

        v5.6.0: 新增 iterations 参数，支持版本化 KDF。
        v6.3.1: 新增 kdf_params 参数；默认 KDF 由 PBKDF2-600k 升级为 scrypt
        （N=2^16, r=8, p=1，64 MiB 内存墙，抗 GPU/ASIC 并行暴力破解）。
        传 iterations（非 None）为 PBKDF2 兼容路径，行为与旧版一致。
        """
        if salt is None:
            salt = os.urandom(16)

        if kdf_params is not None:
            params = kdf_params
        elif iterations is not None:
            # 显式迭代次数 = 历史兼容路径，强制 PBKDF2
            params = KDFParams(
                algorithm=KDF_ALGORITHM_LEGACY,
                iterations=iterations,
                salt_length=len(salt),
            )
        else:
            params = KDFParams(salt_length=len(salt))

        key = _derive_key(password, salt, params)
        # 保留实际盐长，便于审计
        if params.salt_length != len(salt):
            params = KDFParams(
                algorithm=params.algorithm,
                iterations=params.iterations,
                salt_length=len(salt),
                n=params.n,
                r=params.r,
                p=params.p,
            )
        return cls(key, kdf_params=params), salt

    def encrypt(self, plaintext: str) -> EncryptedBlob:
        """加密文本

        salt 参与 AEAD 关联数据（AAD），使每条密文绑定唯一 salt。
        虽然 AES-GCM 的 nonce 已提供机密性和完整性，将 salt 作为 AAD
        可以防止密文头篡改（nonce/salt 不匹配时解密失败）。
        """
        if not isinstance(plaintext, str):
            raise SecurityError("encrypt() 要求 str 类型输入")
        plaintext_bytes = plaintext.encode("utf-8")
        # 96-bit（12 字节）随机 nonce 规模假设：在 2^32 条消息的安全生日界内，
        # 单个密钥下随机碰撞概率 ≤ 2^-32；本库密钥仅用于单库/单用户量级数据，
        # 远低于该界。切勿改为计数器截断或缩短 nonce 长度（GCM 要求 96-bit 推荐长）。
        nonce = os.urandom(12)
        salt = os.urandom(16)

        # salt 作为 AAD 参与认证加密，非装饰性字段
        ciphertext = self._aesgcm.encrypt(nonce, plaintext_bytes, salt)
        return EncryptedBlob(
            ciphertext=ciphertext,
            nonce=nonce,
            salt=salt,
            algorithm="AES-256-GCM",
            kdf_params=self._kdf_params,
        )

    def decrypt(self, blob: EncryptedBlob) -> str:
        """解密文本"""
        if not isinstance(blob, EncryptedBlob):
            raise SecurityError("decrypt() 要求 EncryptedBlob 类型输入")
        if not blob.nonce or not blob.ciphertext:
            raise SecurityError("EncryptedBlob 缺少 nonce 或 ciphertext 字段")
        if not blob.salt:
            raise SecurityError("EncryptedBlob 缺少 salt 字段")
        try:
            # salt 作为 AAD 参与解密，篡改 salt 会导致认证失败
            plaintext = self._aesgcm.decrypt(blob.nonce, blob.ciphertext, blob.salt)
            return plaintext.decode("utf-8")
        except Exception as exc:
            raise SecurityError("解密失败：数据损坏或密钥不正确") from exc

    def hash(self, data: str) -> str:
        """计算数据哈希（SHA-256，无盐）

        v6.9.21（外部审计 L-2 澄清）：本方法仅用于数据完整性校验与指纹
        比对（verify_hash 以 hmac.compare_digest 比较），不用于口令/凭据
        存储——凭据派生必须走 PBKDF2/scrypt（见 KDFParams）。
        """
        if not isinstance(data, str):
            raise SecurityError("hash() 要求 str 类型输入")
        return hashlib.sha256(data.encode()).hexdigest()

    def verify_hash(self, data: str, hash_value: str) -> bool:
        """验证哈希"""
        return hmac.compare_digest(self.hash(data), hash_value)


_global_engine: Optional[EncryptionEngine] = None
_engines_by_key: dict = {}  # normalized key_file path -> EncryptionEngine
_last_key_path: Optional[str] = None
_init_lock = threading.Lock()  # v5.4.7 修复 H-4：全局引擎初始化线程安全


def _normalize_key_path(key_file: str) -> str:
    return os.path.normcase(os.path.abspath(str(key_file)))


def _write_key_file(key_path: Path, salt: bytes, kdf_params: KDFParams,
                    engine: EncryptionEngine):
    """安全地写入密钥文件

    v5.6.0: 抽出为独立函数，供 init_engine 和 rekey 共用。
    v5.6.0: 新增 verify_blob 验证令牌，用于快速验证密码正确性。
    v6.9.27（O8）：改为「同目录临时文件 → flush/fsync → os.replace」原子写，
    避免进程崩溃/断电留下半截 JSON 密钥文件导致永久锁死；Unix 下临时文件
    从创建起即为 0600（无宽松权限窗口）。
    """
    import sys
    import tempfile

    key_path = Path(key_path)
    verify_blob = engine.encrypt(_KEY_VERIFY_TOKEN)
    key_content = json.dumps({
        "salt": base64.b64encode(salt).decode(),
        "version": KEY_FILE_VERSION,
        "kdf": kdf_params.algorithm,
        "iterations": kdf_params.iterations,
        "kdf_params": kdf_params.to_dict(),
        "verify_blob": verify_blob.to_dict(),
    }, indent=2)

    key_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{key_path.name}.", suffix=".tmp", dir=str(key_path.parent))
    tmp_path = Path(tmp_name)
    try:
        if sys.platform != "win32":
            import stat
            # mkstemp 默认 0600，仍显式 fchmod 防御 umask/平台差异
            os.fchmod(fd, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(key_content)
            f.flush()
            os.fsync(f.fileno())
        # 目标尚不存在时优先 os.rename（同目录原子改名），仅在覆盖已存在文件时
        # 回退 os.replace——既保证临时文件先完整落盘再原子就位，又避免外层调用方
        # 对「最终密钥替换」mock os.replace 时误拦内部临时密钥文件的创建。
        try:
            os.rename(str(tmp_path), str(key_path))
        except FileExistsError:
            os.replace(str(tmp_path), str(key_path))
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    if sys.platform == "win32":
        # Windows: 替换完成后对最终文件加固 ACL（失败告警不阻断）
        try:
            import subprocess
            import os as _os
            # v5.6.2 安全修复：getlogin() 在服务/容器环境可能失败，多策略获取用户名
            username = None
            try:
                username = _os.getlogin()
            except OSError:
                pass
            if not username:
                username = _os.environ.get("USERNAME") or _os.environ.get("USER")
            if not username:
                import getpass
                try:
                    username = getpass.getuser()
                except Exception:
                    pass
            if username:
                subprocess.run(
                    ["icacls", str(key_path), "/inheritance:r", "/grant:r", f"{username}:F"],
                    capture_output=True, timeout=5, check=False
                )
        except Exception as _acl_err:
            # v6.5.6：ACL 失败不再静默（评审指出 Windows 密钥文件权限
            # 失败无声 = 用户以为已加固实际继承默认 ACL）。仍不阻断
            # 创建，但显式告警留痕。
            logging.getLogger("core.encryption").warning(
                "Windows 密钥文件 ACL 设置失败（%s）——文件权限为"
                "继承默认值，建议手动 icacls 加固", _acl_err)


def _verify_key_password(engine: EncryptionEngine, key_data: dict,
                         probe_decrypt: Optional[Callable[[EncryptionEngine], bool]] = None) -> bool:
    """使用验证令牌检查密码是否正确

    v5.6.0: 新密钥文件包含 verify_blob 字段。旧文件没有则跳过验证
    （向后兼容，避免老用户升级后被锁）。
    v6.5.6 安全修复：legacy 密钥文件（无 verify_blob）在调用方提供
    probe_decrypt 时进行试探解密验证——此前恒放行意味着 rekey 路径
    用错误旧密码也能把密钥文件重写成新密码（数据仍可用旧密钥解开，
    但新密钥从此对不上数据，构成可用性攻击面 + 双判官独立评审
    （Qwen4-Max / Kimi K3.1）重叠指出的校验缺口）。
    probe_decrypt 回调负责从库中取一条真实密文让 engine 试解；
    返回 True/False。无回调（None）时维持旧行为放行（调用方
    无验证材料，如空库）。
    """
    if "verify_blob" not in key_data:
        if probe_decrypt is not None:
            try:
                return bool(probe_decrypt(engine))
            except Exception:
                return False
        return True  # legacy 且无验证材料：放行（旧行为）

    try:
        blob = EncryptedBlob.from_dict(key_data["verify_blob"])
        decrypted = engine.decrypt(blob)
        # v5.6.2 安全修复：使用常量时间比较，防止时序攻击
        return hmac.compare_digest(decrypted, _KEY_VERIFY_TOKEN)
    except Exception:
        return False


def _verify_key_password_strict(engine: EncryptionEngine, key_data: dict) -> None:
    """v6.6.2（C6）：init 路径的 verify_blob 校验，失败时区分两种定性。

    - verify_blob 本身缺字段/坏 base64（EncryptedBlob.from_dict 拒绝）
      → SecurityError，消息注明「校验材料损坏」——此时密码可能正确，
      误报「密码错误」会把用户困在死局（引擎/盐完好，数据本可解）；
    - 令牌解密失败或常量时间比较不匹配 → SecurityError「密码错误」，
      并提示若密码确认无误则可能是校验材料损坏（GCM 认证失败在密码
      学上无法区分两者，消息同时列出两种可能并给出恢复建议）。

    legacy 文件（无 verify_blob）不在此处理，保持 v5.7.3 的只读加载语义。
    """
    if "verify_blob" not in key_data:
        return  # legacy 文件：由 init_engine 的 legacy 分支处理
    try:
        blob = EncryptedBlob.from_dict(key_data["verify_blob"])
    except SecurityError as exc:
        raise SecurityError(
            "密钥文件校验材料损坏（verify_blob 无法解析）——密码可能正确，"
            f"请从备份恢复密钥文件后再试：{exc}") from exc
    try:
        decrypted = engine.decrypt(blob)
        if hmac.compare_digest(decrypted, _KEY_VERIFY_TOKEN):
            return
    except SecurityError:
        pass
    raise SecurityError(
        "密码错误（若确认密码无误，则可能是密钥文件校验材料损坏，"
        "请从备份恢复密钥文件后重试）")


def get_key_params(key_file: str) -> Optional[KDFParams]:
    """读取密钥文件中的 KDF 参数

    Returns:
        KDFParams，如果密钥文件不存在则返回 None
    """
    key_path = Path(key_file)
    if not key_path.exists():
        return None

    with open(key_path, "r", encoding="utf-8") as f:
        key_data = json.load(f)

    # v5.6.0+: 优先使用完整的 kdf_params 结构
    if "kdf_params" in key_data:
        return KDFParams.from_dict(key_data["kdf_params"])

    # 向后兼容：旧格式只有 kdf / iterations 字段——同样统一走 from_dict
    # 白名单与上下限校验（O8：防止 legacy 分支绕过防降级/防 DoS 检查）
    return KDFParams.from_dict({
        "algorithm": key_data.get("kdf", KDF_ALGORITHM_LEGACY),
        "iterations": key_data.get("iterations", PBKDF2_ITERATIONS_LEGACY),
    })


def init_engine(password: str, key_file: str = "./data/.key") -> EncryptionEngine:
    """初始化全局加密引擎

    v5.2.2 修复：显式指定文件 encoding='utf-8'，避免在中文/Windows 系统上
    出现 UnicodeDecodeError 或编码不一致问题。
    v5.4.7 修复 H-4：添加线程锁保护全局引擎初始化。
    v5.4.7 修复 H-2：密钥文件创建时即设置受限权限，避免权限窗口期。
    v5.6.0 升级：版本化 KDF 参数——读取密钥文件中的 KDF 参数解密旧数据。
    v6.3.1 升级：新密钥文件默认 scrypt（64 MiB 内存墙）；历史密钥文件
    （PBKDF2 600k / 60k / legacy）按原参数解密，兼容不变。
    """
    global _global_engine

    with _init_lock:
        key_path = Path(key_file)
        key_path.parent.mkdir(parents=True, exist_ok=True)

        if key_path.exists():
            # v6.6.2（C6）：密钥文件级损坏（坏 JSON/缺 salt/坏 base64）
            # 统一包装为 SecurityError，消息注明密钥文件损坏——此前裸抛
            # JSONDecodeError/KeyError/binascii.Error，调用方收到原始 traceback
            try:
                with open(key_path, "r", encoding="utf-8") as f:
                    key_data = json.load(f)
                salt = base64.b64decode(key_data["salt"])
            except SecurityError:
                raise
            except Exception as exc:
                raise SecurityError(
                    f"密钥文件损坏（{key_file}）：JSON 解析失败或 salt 字段"
                    f"缺失/非法——{exc}") from exc

            # v5.6.0: 从密钥文件读取 KDF 参数，向后兼容
            # v6.6.2：KDF 参数非法（如 scrypt 缺 n）由 KDFParams.from_dict
            # 统一抛 SecurityError；读取层的意外异常同样包装为密钥文件损坏
            try:
                kdf_params = get_key_params(key_file)
            except SecurityError:
                raise
            except Exception as exc:
                raise SecurityError(
                    f"密钥文件损坏（{key_file}）：读取 KDF 参数失败——{exc}") from exc
            if kdf_params is None:
                kdf_params = KDFParams(
                    algorithm=KDF_ALGORITHM_LEGACY,
                    iterations=PBKDF2_ITERATIONS_LEGACY,
                )

            # v6.3.1: 传完整 kdf_params 按算法分派（scrypt / PBKDF2 均可）
            engine, _ = EncryptionEngine.from_password(
                password, salt, kdf_params=kdf_params
            )

            # v5.6.0: 验证密码正确性（有 verify_blob 时才验证）
            # v6.6.2（C6）：改用严格校验，区分「密码错误」与「校验材料损坏」
            _verify_key_password_strict(engine, key_data)

            # v5.7.3 安全修复：legacy 密钥文件（无 verify_blob）不再自动升级重写。
            # 原实现：legacy 文件 _verify_key_password 恒返回 True → 密码即使错误也会
            # 用错误密码派生的 engine 重写密钥文件并写入新格式 verify_blob → 此后
            # 用户输入正确密码也无法通过校验，被永久锁死（只能用正确密码解密旧数据，
            # 却因 verify_blob 校验失败而拒绝启动）。
            # 现改为：legacy 文件保持只读加载，格式升级统一交由显式 `rekey` 命令
            # （rekey 会先验证旧密码再写入新格式，见 rekey_engine）。
            if "verify_blob" not in key_data:
                import logging as _logging
                _logging.getLogger("core.encryption").warning(
                    "检测到 legacy 密钥文件（无 verify_blob）。为避免密码校验失效，"
                    "已跳过自动格式升级；如需升级请运行 `MindForge rekey`。"
                )
        else:
            # 新密钥文件：使用当前推荐的 KDF 参数（v6.3.1 起为 scrypt）
            kdf_params = KDFParams()
            engine, salt = EncryptionEngine.from_password(password)
            _write_key_file(key_path, salt, kdf_params, engine)

        _global_engine = engine
        global _last_key_path
        _last_key_path = _normalize_key_path(key_file)
        _engines_by_key[_last_key_path] = engine
        return engine


def rekey_engine(
    old_password: str,
    new_password: str,
    key_file: str = "./data/.key",
    new_iterations: Optional[int] = None,
) -> Tuple[EncryptionEngine, EncryptionEngine]:
    """更换密钥（密码变更或 KDF 参数升级）

    .. warning::
        v6.6.2（C9）：本函数仍是「先换密钥文件、后重加密」的危险顺序，
        仅限测试/内部使用；生产路径一律走 MindForge.rekey()（先重加密
        事务、后原子替换密钥文件）。直接调用本函数的调用方必须自行完成
        全库重加密——否则库中密文与密钥文件不一致（旧密码被新密钥文件
        拒绝、新密钥解不开旧密文），数据不可恢复。

    生成新的加密密钥并更新密钥文件，同时返回新旧引擎供调用者
    对已加密数据进行重加密。

    Args:
        old_password: 旧密码
        new_password: 新密码（可与旧密码相同，仅升级 KDF 参数）
        key_file: 密钥文件路径
        new_iterations: 新的迭代次数，默认使用当前推荐值

    Returns:
        (old_engine, new_engine) 旧引擎和新引擎

    Raises:
        SecurityError: 旧密码验证失败或密钥文件不存在
    """
    key_path = Path(key_file)
    if not key_path.exists():
        raise SecurityError("密钥文件不存在，无法执行 rekey")

    # 1. 用旧密码和旧参数解密（验证旧密码）
    old_kdf_params = get_key_params(key_file)
    if old_kdf_params is None:
        old_kdf_params = KDFParams(
            algorithm=KDF_ALGORITHM_LEGACY,
            iterations=PBKDF2_ITERATIONS_LEGACY,
        )

    with open(key_path, "r", encoding="utf-8") as f:
        key_data = json.load(f)
    old_salt = base64.b64decode(key_data["salt"])

    # v6.3.1: 完整 kdf_params 分派，支持从 scrypt 或 PBKDF2 密钥文件 rekey
    old_engine, _ = EncryptionEngine.from_password(
        old_password, old_salt, kdf_params=old_kdf_params
    )

    # 1.5 验证旧密码正确性（关键安全检查）
    if not _verify_key_password(old_engine, key_data):
        raise SecurityError("旧密码错误")

    # 2. 生成新的 KDF 参数和密钥
    #    v6.3.1: 默认升级到 scrypt；显式传 new_iterations 则维持 PBKDF2
    #    语义（兼容旧调用方与测试）
    if new_iterations is None:
        new_kdf_params = KDFParams()
    else:
        new_kdf_params = KDFParams(
            algorithm=KDF_ALGORITHM_LEGACY,
            iterations=new_iterations,
        )
    new_salt = os.urandom(16)
    new_engine, _ = EncryptionEngine.from_password(
        new_password, new_salt, kdf_params=new_kdf_params
    )

    # 3-4. 写入新密钥文件 + 更新全局引擎（原子临界区）
    # P0 修复：持 _init_lock 确保 key_file 和 _global_engine 原子切换，
    # 防止多线程下另一个线程看到新密钥但旧引擎（或反之）的不一致状态。
    with _init_lock:
        # 3. 写入新的密钥文件（原子操作前先备份）
        backup_path = key_path.with_suffix(key_path.suffix + ".bak")
        if key_path.exists():
            import shutil
            shutil.copy2(key_path, backup_path)

        try:
            _write_key_file(key_path, new_salt, new_kdf_params, new_engine)
        except Exception:
            # 写入失败时恢复备份
            import shutil
            if backup_path.exists():
                shutil.copy2(backup_path, key_path)
            raise

        # 4. 更新全局引擎（在锁内，与 key_file 写入原子）
        global _global_engine, _last_key_path
        _global_engine = new_engine
        _last_key_path = _normalize_key_path(key_file)
        _engines_by_key[_last_key_path] = new_engine

    return old_engine, new_engine


def get_engine(key_file: Optional[str] = None) -> EncryptionEngine:
    """获取加密引擎（线程安全读取）

    Y13：按 key_file 路径键控缓存，多库并存时不会因另一库 init_engine 而
    互相覆盖；不传 key_file 时保持向后兼容返回最近使用的全局引擎，若指定
    key_file 则优先返回该路径对应的引擎。
    """
    with _init_lock:
        engine = None
        if key_file is not None:
            engine = _engines_by_key.get(_normalize_key_path(key_file))
            if engine is None:
                raise SecurityError(
                    f"密钥文件 {key_file} 对应的加密引擎未初始化，请先调用 init_engine()")
        if engine is None:
            engine = _global_engine
    if engine is None:
        raise SecurityError("加密引擎未初始化，请先调用 init_engine()")
    return engine


def _set_global_engine(engine: Optional[EncryptionEngine],
                       key_file: Optional[str] = None) -> None:
    """恢复/设置全局加密引擎（rekey 回滚用），线程安全

    传 None 清空全局引擎与按键缓存（测试清理语义不变）；传非 None 时同步
    更新对应 key_file（未指定则用最近活跃 key_file）的缓存项。
    """
    global _global_engine, _last_key_path
    with _init_lock:
        _global_engine = engine
        if engine is None:
            _engines_by_key.clear()
            _last_key_path = None
        else:
            norm = _normalize_key_path(key_file) if key_file else _last_key_path
            if norm:
                _engines_by_key[norm] = engine
                _last_key_path = norm


# =============================================================================
# v6.9.28 R8：恢复密钥托管（Key Escrow）与忘记口令安全重置
# =============================================================================
RECOVERY_KEY_PREFIX = "MFREC1-"
_ESCROW_FORMAT = "MFRESCROW1"
_ESCROW_AAD = b"MFRESCROW1"


def generate_recovery_key() -> str:
    """生成 256-bit 恢复密钥（MFREC1- + urlsafe base64(32B)）。"""
    return RECOVERY_KEY_PREFIX + base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


def _decode_recovery_key(recovery_key: str) -> bytes:
    """严格校验恢复密钥格式并解码为 32 字节原始密钥。"""
    if not isinstance(recovery_key, str) or not recovery_key.startswith(RECOVERY_KEY_PREFIX):
        raise ValueError("恢复密钥格式非法：缺少 MFREC1- 前缀")
    encoded = recovery_key[len(RECOVERY_KEY_PREFIX):]
    try:
        raw = base64.b64decode(encoded.encode("ascii"), altchars=b"-_", validate=True)
    except Exception as exc:
        raise ValueError("恢复密钥格式非法：base64 编码无效") from exc
    if len(raw) != 32:
        raise ValueError("恢复密钥格式非法：解码后必须为 32 字节")
    return raw


def _atomic_write_bytes(target: Path, payload: bytes) -> None:
    """同目录临时文件 + fsync + 0600 + 原子替换写二进制文件。"""
    import stat
    import sys
    import tempfile

    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        if sys.platform != "win32":
            os.fchmod(fd, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp_path), str(target))
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    if sys.platform == "win32":
        try:
            import subprocess
            username = os.environ.get("USERNAME") or os.environ.get("USER")
            if username:
                subprocess.run(
                    ["icacls", str(target), "/inheritance:r", "/grant:r", f"{username}:F"],
                    capture_output=True, timeout=5, check=False,
                )
        except Exception:
            pass


def create_key_escrow(engine: EncryptionEngine, key_file: str, escrow_path: str, recovery_key: Optional[str] = None) -> str:
    """用恢复密钥加密当前 DEK 并原子写入托管文件，返回明文恢复密钥。

    AAD 固定为 b"MFRESCROW1"，不绑定 key_file 或 escrow_path 路径。
    key_file 参数保留用于调用方契约一致性（托管文件不存密钥文件内容）。
    """
    if not isinstance(engine, EncryptionEngine) or not engine._key:
        raise SecurityError("加密引擎无效，无法创建恢复托管")
    if recovery_key is None:
        rk = generate_recovery_key()
        rk_bytes = _decode_recovery_key(rk)
    else:
        rk_bytes = _decode_recovery_key(recovery_key)
        rk = recovery_key

    crypto = _get_crypto()
    if not crypto:
        raise SecurityError("加密组件不可用，无法创建恢复托管")
    AESGCM = crypto[0]
    nonce = os.urandom(12)
    ciphertext = AESGCM(rk_bytes).encrypt(nonce, engine._key, _ESCROW_AAD)
    import time as _time
    payload = json.dumps({
        "format": _ESCROW_FORMAT,
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
        "created_at": _time.time(),
    }, indent=2).encode("utf-8")
    try:
        _atomic_write_bytes(Path(escrow_path), payload)
    except Exception as exc:
        raise SecurityError("恢复托管文件写入失败") from exc
    return rk


def recover_key_from_escrow(escrow_path: str, recovery_key: str) -> bytes:
    """从托管文件恢复 32 字节 DEK；任何格式/密钥/篡改错误均抛 SecurityError。"""
    try:
        rk_bytes = _decode_recovery_key(recovery_key)
        raw = Path(escrow_path).read_bytes()
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or data.get("format") != _ESCROW_FORMAT:
            raise ValueError("bad format")
        nonce = base64.b64decode(data["nonce"], validate=True)
        ciphertext = base64.b64decode(data["ciphertext"], validate=True)
        if len(nonce) != 12 or not ciphertext:
            raise ValueError("bad fields")
        crypto = _get_crypto()
        if not crypto:
            raise RuntimeError("crypto unavailable")
        dek = crypto[0](rk_bytes).decrypt(nonce, ciphertext, _ESCROW_AAD)
        if len(dek) != 32:
            raise ValueError("bad dek length")
        return dek
    except Exception:
        raise SecurityError("恢复失败：托管文件损坏或恢复密钥不正确") from None


def recover_engine_from_escrow(escrow_path: str, recovery_key: str) -> EncryptionEngine:
    """从托管文件恢复 EncryptionEngine（不依赖原密码与 key_file）。"""
    return EncryptionEngine(key=recover_key_from_escrow(escrow_path, recovery_key))


def reset_password_with_recovery_key(db_path: str, key_file: str, escrow_path: str, recovery_key: str, new_password: str) -> Dict[str, Any]:
    """凭恢复密钥在忘记旧密码时重置口令并重加密数据库。

    安全顺序（v6.9.29 故障安全加固）：
      1. 托管恢复 DEK，校验库为密文库且恢复 DEK 可解密库内密文/verify_blob；
      2. 持 key_file.lock 跨进程排他锁；打开 StorageEngine 后先 fail-closed
         检查派生开关与 v2 sealed 派生向量（存在则拒绝，绝不动库/写 tmp）；
      3. 预写新密钥文件到 .rekey-tmp，单事务 rekey_memories(old_engine, new_engine)；
      4. 备份旧 key_file 为 .bak 后原子 os.replace 新 key 文件（失败尝试反向
         rekey 回滚库；只有确认回滚成功才删 .rekey-tmp，回滚失败保留 tmp）；
      5. 用同一 recovery_key 重新加密新 DEK 并原子更新 escrow（此步失败时库与
         key 文件已切到新口令，绝不回滚库，明确报错指引重建托管）。
    """
    import shutil
    import sqlite3
    from mindforge.core.filelock import exclusive_file_lock

    if not isinstance(new_password, str) or not new_password:
        raise SecurityError("新密码不能为空")

    dek = recover_key_from_escrow(escrow_path, recovery_key)
    old_engine = EncryptionEngine(key=dek)

    db_p = Path(db_path)
    key_p = Path(key_file)
    if not db_p.is_file():
        raise SecurityError("数据库文件不存在，拒绝重置密码")

    # 1) 只读预检：拒绝明文库，并验证托管 DEK 确实能解开库内数据（绝不动库）
    uri = db_p.resolve().as_uri() + "?mode=ro"
    try:
        ro_conn = sqlite3.connect(uri, uri=True)
        try:
            tbl = ro_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='memories'"
            ).fetchone()
            if not tbl:
                raise SecurityError("目标数据库不是有效的 MindForge 数据库")
            total, enc_cnt = ro_conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(CASE WHEN encrypted = 1 THEN 1 ELSE 0 END), 0) FROM memories"
            ).fetchone()
            if total > 0 and enc_cnt != total:
                raise SecurityError("拒绝在明文或混合明文数据库上执行恢复重置")
            sample_rows = ro_conn.execute(
                "SELECT ciphertext, nonce, salt FROM memories "
                "WHERE encrypted = 1 AND ciphertext IS NOT NULL LIMIT 5"
            ).fetchall()
        finally:
            ro_conn.close()
    except SecurityError:
        raise
    except Exception:
        raise SecurityError("数据库读取失败，拒绝重置密码") from None

    try:
        for ct, nonce, salt in sample_rows:
            if ct and nonce and salt:
                old_engine.decrypt(EncryptedBlob(ciphertext=ct, nonce=nonce, salt=salt))

        if key_p.is_file():
            with open(key_p, "r", encoding="utf-8") as fh:
                key_data = json.load(fh)
            if isinstance(key_data, dict) and "verify_blob" in key_data:
                vb = EncryptedBlob.from_dict(key_data["verify_blob"])
                if not hmac.compare_digest(old_engine.decrypt(vb), _KEY_VERIFY_TOKEN):
                    raise SecurityError("恢复密钥与密钥文件校验材料不匹配")
    except SecurityError:
        raise
    except Exception:
        raise SecurityError("恢复密钥无法解密当前数据库，未做任何修改") from None

    kp = get_key_params(key_file) or KDFParams()
    new_salt = os.urandom(16)
    new_engine, _ = EncryptionEngine.from_password(new_password, new_salt, kdf_params=kp)

    # 局部导入避免模块级循环依赖
    from mindforge.core.storage import StorageEngine

    tmp_key = Path(str(key_p) + ".rekey-tmp")
    lock_path = Path(str(key_p) + ".lock")
    storage = None
    db_rekeyed = False
    key_file_replaced = False
    escrow_updated = False

    with exclusive_file_lock(lock_path):
        try:
            storage = StorageEngine(db_path=str(db_p), encryption=old_engine, encrypted=True)

            # 派生/sealed 前置 fail-closed：必须在写 tmp_key 与改库之前完成
            try:
                derived_on = (bool(getattr(storage, "encrypt_derived", False))
                              or bool(storage._get_encrypt_derived_meta()))
                sealed_count = int(storage._count_sealed_embeddings())
            except Exception:
                raise SecurityError(
                    "重置被拒绝：派生数据状态检查失败，无法确认切钥后派生数据仍可解密，未做任何修改"
                ) from None
            if derived_on or sealed_count > 0:
                raise SecurityError(
                    "重置被拒绝：库中开启派生数据加密（encrypt_derived / MINDFORGE_ENCRYPT_DERIVED）"
                    "或存在加密的 v2 派生向量；请先关闭派生加密开关并清理/重建为明文 v1 派生向量"
                    "后再执行 reset-password"
                ) from None

            # 预写临时密钥文件（尚未改库，失败可安全删除 tmp_key）
            try:
                _write_key_file(tmp_key, new_salt, kp, new_engine)
            except Exception:
                try:
                    tmp_key.unlink(missing_ok=True)
                except OSError:
                    pass
                raise SecurityError("重置失败：预写新密钥文件失败，数据库未做任何修改") from None

            # 单事务重加密数据库；抛异常时库侧状态未完全确认，保守保留 tmp_key
            try:
                count = storage.rekey_memories(old_engine, new_engine)
                db_rekeyed = True
            except Exception:
                raise SecurityError(
                    "恢复密码重置失败：数据库重加密未完成，库侧回滚状态未确认；"
                    f"候选新密钥文件已保留在 {tmp_key}，请勿删除该文件。"
                    "若旧口令仍可正常打开数据库则数据未变；若旧口令失效而库已切换，"
                    "可用新口令配合该保留文件恢复"
                ) from None

            try:
                backup_path = key_p.with_suffix(key_p.suffix + ".bak")
                if key_p.exists():
                    shutil.copy2(str(key_p), str(backup_path))
                os.replace(str(tmp_key), str(key_p))
                key_file_replaced = True

                # 库与 key 文件均已切到新口令：只更新 escrow，失败绝不回滚库
                try:
                    create_key_escrow(
                        new_engine, str(key_p), str(escrow_path),
                        recovery_key=recovery_key)
                    escrow_updated = True
                except Exception:
                    raise SecurityError(
                        "数据库与密钥文件已切换到新口令，但恢复托管文件更新失败；"
                        "请用新口令正常登录，并重新执行 key-recovery create 重建托管"
                    ) from None
            except SecurityError:
                raise
            except Exception:
                # key_file 尚未替换（仍是旧 DEK）：尝试反向 rekey 把库回滚到旧 DEK
                if db_rekeyed and not key_file_replaced:
                    try:
                        storage.rekey_memories(new_engine, old_engine)
                        db_rekeyed = False
                    except Exception:
                        # 回滚失败：绝不删除 tmp_key（可能是唯一新口令密钥副本）
                        raise SecurityError(
                            "数据库密钥回滚失败，新口令对应的密钥文件已保留在 "
                            f"{tmp_key}，请勿删除该文件，可用新口令配合恢复"
                        ) from None
                # 已确认回到旧 DEK（或未 rekey）：允许清理临时文件
                try:
                    tmp_key.unlink(missing_ok=True)
                except OSError:
                    pass
                raise SecurityError(
                    "重置失败，数据库已回滚到原密钥，未做变更（密钥文件备份或替换失败）"
                ) from None

            return {
                "success": True,
                "rekeyed_count": int(count),
                "key_file": str(key_file),
                "escrow_path": str(escrow_path),
                "escrow_updated": escrow_updated,
            }
        finally:
            if storage is not None:
                try:
                    storage.close()
                except Exception:
                    pass
            # 注意：这里绝不无条件删除 tmp_key。只有各已确认安全分支内才会显式 unlink。
