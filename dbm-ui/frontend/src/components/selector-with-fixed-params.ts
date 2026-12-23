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

/** 选择器查询函数上的固定参数元数据 key，用 Symbol 避免与业务字段撞名 */
export const FIXED_PARAMS: unique symbol = Symbol('FIXED_PARAMS');

export type FixedParamValue = string | number | boolean | Array<string | number>;

export type FixedParams = Record<string, FixedParamValue>;

/** 带固定参数元数据的查询函数，必填元数据，漏挂时 TS 报错 */
export type TaggedDataSource = ((params: any) => Promise<any>) & {
  [FIXED_PARAMS]: FixedParams;
};

/**
 * 给查询函数挂上固定参数元数据。
 * 返回新函数，避免同一函数被多次挂载时元数据互相覆盖。
 */
export const withFixedParams = (
  fixedParams: FixedParams,
  dataSource: (params: any) => Promise<any>,
): TaggedDataSource => {
  const tagged = ((params: any) => dataSource(params)) as TaggedDataSource;
  Object.defineProperty(tagged, FIXED_PARAMS, { value: fixedParams });
  return tagged;
};

/**
 * 读取查询函数上的固定参数元数据；未传查询函数时返回空对象。
 */
export const getFixedParams = (dataSource?: (params: any) => Promise<any>): FixedParams =>
  (dataSource as TaggedDataSource | undefined)?.[FIXED_PARAMS] ?? {};

/**
 * 合并固定参数到请求参数：命中筛选项时用户筛选优先，未命中筛选项时固定值始终生效。
 */
export const mergeFixedParams = (
  userParams: Record<string, unknown>,
  fixedParams: FixedParams,
  filterFields: Set<string>,
): Record<string, unknown> => {
  const result = { ...userParams };
  Object.entries(fixedParams).forEach(([key, value]) => {
    if (filterFields.has(key)) {
      if (!result[key]) {
        result[key] = value;
      }
    } else {
      result[key] = value;
    }
  });
  return result;
};

/**
 * 把候选项收敛到固定值集合，支持逗号分隔多值。
 */
export const restrictCandidates = <T extends { label: string; value: string | number }>(
  options: T[],
  fixedValue?: FixedParamValue,
): T[] => {
  if (fixedValue === undefined) {
    return options;
  }
  const values = Array.isArray(fixedValue) ? fixedValue : String(fixedValue).split(',');
  const allowed = new Set(values.map(String));
  return options.filter((item) => allowed.has(String(item.value)));
};
