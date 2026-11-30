-- migration: 0002_v676.up.sql
-- target_version: 2
-- description: v6.7.6 全部增量 DDL —— meta 表(F5) + 复合索引(F23) + 归档密文列(F24)
--
-- 设计约束（Q6 / 避免批次冲突）：v6.7.6 的全部 DDL 只在本脚本写全。
-- 批次 B 只补 F24 的 Python 读写逻辑，批次 D 只做 F23 的 EXPLAIN 验证。
-- CREATE TABLE / CREATE INDEX 使用 IF NOT EXISTS；SQLite 的 ADD COLUMN
-- 没有 IF NOT EXISTS 语法，执行器对 "duplicate column name" 做幂等容忍。
-- 所有新增列均带 DEFAULT，旧版本二进制面对新库仍可打开。

-- F5：派生数据开关状态持久化
CREATE TABLE IF NOT EXISTS mindforge_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- F23：高价值复合索引（只读新增，低基数单列索引保持不动）
CREATE INDEX IF NOT EXISTS idx_memories_category_created ON memories(category, created_at);
CREATE INDEX IF NOT EXISTS idx_memories_layer_created ON memories(layer, created_at);
CREATE INDEX IF NOT EXISTS idx_memories_valid_window ON memories(valid_from, valid_to);

-- F24：归档表保留原记录的加密字段（带 DEFAULT，旧归档读为 encrypted=0）
ALTER TABLE archived_memories ADD COLUMN encrypted INTEGER DEFAULT 0;
ALTER TABLE archived_memories ADD COLUMN ciphertext BLOB;
ALTER TABLE archived_memories ADD COLUMN nonce BLOB;
ALTER TABLE archived_memories ADD COLUMN salt BLOB;
ALTER TABLE archived_memories ADD COLUMN kdf_params TEXT DEFAULT '';
