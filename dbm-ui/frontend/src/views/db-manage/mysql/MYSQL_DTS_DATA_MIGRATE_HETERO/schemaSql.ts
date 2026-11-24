/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 *
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 *
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 *
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed
 * on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for
 * the specific language governing permissions and limitations under the License.
 */

import { getDtsSchemaShardkey } from '@services/source/mysqlToolbox';

export interface SchemaStats {
  missing: number;
  total: number;
}

// 再次提单和详情页按文件路径补查统计，不解析 SQL 原文。
export const getSchemaStats = async (filePath: string): Promise<SchemaStats> => {
  const path = filePath.replace(/^\/+/, '');
  const separator = path.lastIndexOf('/');
  const data = await getDtsSchemaShardkey({ file: path.slice(separator + 1), path: path.slice(0, separator) });
  return {
    missing: data.db_tables.reduce((count, db) => count + db.tables.filter((table) => !table.shard_key).length, 0),
    total: data.total_table_count,
  };
};

export const getSchemaSummary = (
  stats: SchemaStats | undefined,
  translate: (key: string, named: Record<string, number>) => string,
  emptyText = '--',
) => {
  if (!stats) return emptyText;
  return `${translate('共 n 张表', { n: stats.total })}${stats.missing ? `，${translate('n 张缺 shardkey', { n: stats.missing })}` : ''}`;
};
