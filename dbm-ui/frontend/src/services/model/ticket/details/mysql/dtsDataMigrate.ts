import type { DetailBase, DetailClusters, DetailSpecs } from '../common';

/**
 * MySQL DTS 同名迁移
 */

export interface DtsDataMigrate extends DetailBase {
  backup_locale: 'master' | 'slave';
  clusters?: DetailClusters;
  infos: {
    dts_resource: {
      deploy: {
        cluster_name: string;
        deploy_path: string;
        master_ha: boolean;
      };
      mode: string | null;
    };
    migrate: {
      one_to_one: {
        source: {
          cluster_id: number;
          sync_scope: {
            db_patterns: string[];
            ignore_dbs: string[];
            ignore_tables: string[];
            table_patterns: string[];
          };
        };
        target: {
          cluster_id: number;
          target_spider?: string | null;
        };
        task_name: string;
      };
      topology: 'one_to_one';
    };
    resource_spec: {
      master: {
        count: number;
        label_names?: string[];
        labels?: string[];
        spec_id: number;
      };
      worker: {
        count: number;
        label_names?: string[];
        labels?: string[];
        spec_id: number;
      };
    };
    source_role: 'master' | 'slave';
  }[];
  specs?: DetailSpecs;
  task: {
    collation_compatible?: 'strict' | 'loose';
    on_duplicate: 'error' | 'replace' | 'ignore';
  };
}
