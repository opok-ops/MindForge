-- migration: 0002_v676.down.sql
-- target_version: 1
-- description: 反向撤销 0002_v676.up.sql 的结构变更
--
-- SQLite 3.35+ 支持 DROP COLUMN；低版本 SQLite 由执行器容忍
-- "cannot drop columns" / "no such column" 并跳过，版本仍如实回退。
DROP INDEX IF EXISTS idx_memories_valid_window;
DROP INDEX IF EXISTS idx_memories_layer_created;
DROP INDEX IF EXISTS idx_memories_category_created;

DROP TABLE IF EXISTS mindforge_meta;

ALTER TABLE archived_memories DROP COLUMN kdf_params;
ALTER TABLE archived_memories DROP COLUMN salt;
ALTER TABLE archived_memories DROP COLUMN nonce;
ALTER TABLE archived_memories DROP COLUMN ciphertext;
ALTER TABLE archived_memories DROP COLUMN encrypted;
