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

const ipv4Regex = '(?:25[0-5]|2[0-4]\\d|1\\d\\d|[1-9]\\d|\\d)(?:\\.(?:25[0-5]|2[0-4]\\d|1\\d\\d|[1-9]\\d|\\d)){3}';
const ipv6Regex =
  '\\s*((([0-9A-Fa-f]{1,4}:){7}([0-9A-Fa-f]{1,4}|:))|(([0-9A-Fa-f]{1,4}:){6}(:[0-9A-Fa-f]{1,4}|((25[0-5]|2[0-4]\\d|1\\d\\d|[1-9]?\\d)(\\.(25[0-5]|2[0-4]\\d|1\\d\\d|[1-9]?\\d)){3})|:))|(([0-9A-Fa-f]{1,4}:){5}(((:[0-9A-Fa-f]{1,4}){1,2})|:((25[0-5]|2[0-4]\\d|1\\d\\d|[1-9]?\\d)(\\.(25[0-5]|2[0-4]\\d|1\\d\\d|[1-9]?\\d)){3})|:))|(([0-9A-Fa-f]{1,4}:){4}(((:[0-9A-Fa-f]{1,4}){1,3})|((:[0-9A-Fa-f]{1,4})?:((25[0-5]|2[0-4]\\d|1\\d\\d|[1-9]?\\d)(\\.(25[0-5]|2[0-4]\\d|1\\d\\d|[1-9]?\\d)){3}))|:))|(([0-9A-Fa-f]{1,4}:){3}(((:[0-9A-Fa-f]{1,4}){1,4})|((:[0-9A-Fa-f]{1,4}){0,2}:((25[0-5]|2[0-4]\\d|1\\d\\d|[1-9]?\\d)(\\.(25[0-5]|2[0-4]\\d|1\\d\\d|[1-9]?\\d)){3}))|:))|(([0-9A-Fa-f]{1,4}:){2}(((:[0-9A-Fa-f]{1,4}){1,5})|((:[0-9A-Fa-f]{1,4}){0,3}:((25[0-5]|2[0-4]\\d|1\\d\\d|[1-9]?\\d)(\\.(25[0-5]|2[0-4]\\d|1\\d\\d|[1-9]?\\d)){3}))|:))|(([0-9A-Fa-f]{1,4}:){1}(((:[0-9A-Fa-f]{1,4}){1,6})|((:[0-9A-Fa-f]{1,4}){0,4}:((25[0-5]|2[0-4]\\d|1\\d\\d|[1-9]?\\d)(\\.(25[0-5]|2[0-4]\\d|1\\d\\d|[1-9]?\\d)){3}))|:))|(:(((:[0-9A-Fa-f]{1,4}){1,7})|((:[0-9A-Fa-f]{1,4}){0,5}:((25[0-5]|2[0-4]\\d|1\\d\\d|[1-9]?\\d)(\\.(25[0-5]|2[0-4]\\d|1\\d\\d|[1-9]?\\d)){3}))|:)))(%.+)?\\s*';
const portRegex = '([1-9][0-9]{0,3}|[1-5][0-9]{4}|6[0-4][0-9]{3}|65[0-4][0-9]{2}|655[0-2][0-9]|6553[0-5])';
const domain = '(?=^.{3,255}$)[a-zA-Z0-9][-a-zA-Z0-9]{0,62}(\\.[a-zA-Z0-9][-a-zA-Z0-9]{0,62})+';

/**
 * 集群名 格式正则，不能以连字符开头或结尾
 */
export const clusterNameFormatRegx = /^(?!-).*(?<!-)$/;

/**
 * 集群名 符号正则，非中文、大写、空格、下划线或特殊符号
 */
export const clusterNameSymbolRegx = /^[a-z0-9-]+$/;

/**
 * 业务code 正则，非中文、大写、空格、下划线或特殊符号
 */
export const bizCodeRegx = /^[a-z0-9][a-z0-9-]*$/;

/**
 * ipv4 正则
 */
export const ipv4 = new RegExp(`^${ipv4Regex}$`);

/**
 * ipv6 正则
 */
export const ipv6 = new RegExp(`^${ipv6Regex}$`);

/**
 * ip:port 正则
 */
export const ipPort = new RegExp(`^${ipv4Regex}:${portRegex}$`);

/**
 * 端口正则
 */
export const port = new RegExp(`^${portRegex}$`);

/**
 * 正整数 正则
 */
export const integerRegx = /^[1-9]+$/;

export const domainRegex = new RegExp(`^${domain}$`);

/**
 * 域名:port 正则
 */
export const domainPort = new RegExp(`^${domain}:${portRegex}$`);

/**
 * 域名搜索格式校验：排除 IP:Port（归实例搜索），CLB 等入口可能是纯 IPv4，放行；
 * 在排除的基础上只允许英文字母、数字、点、连字符，且至少包含一个字母或数字，支持模糊搜索
 */
export const isValidDomainSearchValue = (value: string) =>
  !ipPort.test(value) && /^(?=.*[a-zA-Z0-9])[a-zA-Z0-9.-]+$/.test(value);

/**
 * IPv4 搜索格式校验
 */
export const isValidIpv4SearchValue = (value: string) => ipv4.test(value);

/**
 * IP:Port 搜索格式校验
 */
export const isValidIpPortSearchValue = (value: string) => ipPort.test(value);

/**
 * IPv4 或 IP:Port 搜索格式校验
 */
export const isValidIpOrIpPortSearchValue = (value: string) => ipv4.test(value) || ipPort.test(value);

/**
 * IPv4:Port 或 域名:Port 搜索格式校验
 */
export const isValidIpOrDomainPortSearchValue = (value: string) => ipPort.test(value) || domainPort.test(value);

/**
 * 端口搜索格式校验
 */
export const isValidPortSearchValue = (value: string) => port.test(value);

/**
 * 十六进制 ID 搜索格式校验
 */
export const isValidHexSearchValue = (value: string) => /^[0-9a-fA-F]+$/.test(value);

/**
 * 非负整数 ID 搜索格式校验
 */
export const isValidIntegerSearchValue = (value: string) => /^\d+$/.test(value);

/**
 * 管控区域:IP
 */
export const netIp = new RegExp(`^\\d+:${ipv4Regex}$`);

/**
 * 数据库/表名称限制正则
 */
export const dbRegex = /^[a-zA-Z0-9][-_a-zA-Z0-9]*([a-zA-Z0-9]|%)$/;

/**
 * 批量搜索分隔符，支持 中英竖线、中英逗号、中英分号、顿号、制表符、换行符、斜线
 */
export const batchSplitRegex = /\s*[｜|，,；;、\t\n/\s]\s*/g;

/**
 * 批量录入分隔符，支持 中英竖线、中英逗号、中英分号、顿号、制表符、斜线
 */
export const batchInputSplitRegex = /\s*[｜|，,；;、\t/\s]\s*/g;

/**
 * 版本号正则，格式为 x.x.x 或 x.x
 */
export const versionRegex = /\b(\d+\.\d+(\.\d+)?)\b/;

/**
 * 标签值正则，支持中文、英文、数字、下划线、中划线、英文句号，长度不能超过100个字符
 */
export const tagValueRegex = /^[\u4e00-\u9fa5a-zA-Z0-9_\-.]{1,100}$/;

/**
 * 标签键正则，支持中文、英文、数字、下划线、中划线、英文句号，长度不能超过50个字符
 */
export const tagKeyRegex = /^[\u4e00-\u9fa5a-zA-Z0-9_\-.]{1,50}$/;

/**
 * 告警组名称正则 中文、字母、数字、空格，及 ` - _ .`
 */
export const noticeGroupNameRegex = new RegExp(`^[\u4e00-\u9fff\u3400-\u4dbf0-9A-Za-z\\._\\-\\s]+$`);
