USE bkbase_dbs;

SET NAMES utf8;

--
-- Table structure for table tb_vm_cluster_binding
--
CREATE TABLE IF NOT EXISTS tb_vm_cluster_binding (
    id bigint PRIMARY KEY AUTO_INCREMENT COMMENT '主键 id',
    select_cluster_id bigint NOT NULL COMMENT 'select 拓扑集群，关联 tb_k8s_crd_cluster 主键 id',
    storage_cluster_id bigint NOT NULL COMMENT 'cluster 拓扑集群，关联 tb_k8s_crd_cluster 主键 id，非 vmstorage 组件 id',
    created_by varchar(50) NOT NULL COMMENT '创建者',
    created_at timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    updated_by varchar(50) NOT NULL COMMENT '更新者',
    updated_at timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
    UNIQUE KEY uk_select_storage (select_cluster_id, storage_cluster_id),
    KEY idx_storage_select (storage_cluster_id, select_cluster_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8 COMMENT 'VictoriaMetrics select 与 cluster 拓扑集群绑定关系表';
