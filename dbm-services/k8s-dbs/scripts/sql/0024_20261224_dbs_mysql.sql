USE bkbase_dbs;
SET NAMES utf8;

SET @sql = (SELECT IF(
    (SELECT COUNT(*) FROM INFORMATION_SCHEMA.STATISTICS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'tb_k8s_crd_cluster' AND INDEX_NAME = 'idx_dbm_cluster_id') = 0,
    'CREATE INDEX idx_dbm_cluster_id ON tb_k8s_crd_cluster (dbm_cluster_id)',
    'SELECT 1'
));
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;
