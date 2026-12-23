import _ from 'lodash';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';

import MonitorPolicyModel from '@services/model/monitor/monitor-policy';
import { listGroupName } from '@services/source/monitorNoticeGroup';
import { getUserList } from '@services/source/user';

import { DBTypes } from '@common/const';
import { isValidIntegerSearchValue } from '@common/regex';

import { type Props as QuickSearchProps } from '@components/db-quick-search/bk-quick-search/Index.vue';

enum TargetLevelFilter {
  CUSTOM = 'custom',
  INNER = 'inner',
}
export const useStrategyQuickSearch = (isPlatform: boolean, dbType: DBTypes) => {
  const { t } = useI18n();

  const searchValue = ref<Record<string, string>>({});
  const isSearching = computed(() => Object.keys(searchValue.value).length > 0);

  const quickSearchData = _.filter(
    [
      {
        description: t('模糊'),
        id: 'name',
        name: t('策略名称'),
        type: 'input',
      },
      isPlatform && {
        id: 'id',
        name: t('策略 ID'),
        type: 'input',
        validator: isValidIntegerSearchValue,
      },
      !isPlatform && {
        description: t('模糊'),
        id: 'target_keyword',
        name: t('监控目标'),
        type: 'input',
      },
      {
        id: 'is_enabled',
        // 筛选值全链路是字符串，选项 value 也用字符串，否则从 URL 恢复时勾选态对不上
        list: [
          {
            label: t('已启用'),
            value: 'true',
          },
          {
            label: t('已停用'),
            value: 'false',
          },
        ],
        name: t('启停状态'),
        type: 'single',
      },
      !isPlatform && {
        id: 'target_level',
        list: [
          {
            label: t('内置'),
            value: TargetLevelFilter.INNER,
          },
          {
            label: t('自定义'),
            value: TargetLevelFilter.CUSTOM,
          },
        ],
        name: t('策略来源'),
        type: 'multiple',
      },
      !isPlatform && {
        id: 'policy_type',
        list: [
          {
            label: t('单指标'),
            value: MonitorPolicyModel.SINGLE,
          },
          {
            label: t('多指标'),
            value: MonitorPolicyModel.MULTI,
          },
          {
            label: 'PromQL',
            value: MonitorPolicyModel.PROMQL,
          },
        ],
        name: t('策略类型'),
        type: 'single',
      },
      !isPlatform && {
        id: 'notify_groups',
        name: t('告警组'),
        remoteImmediate: true,
        remoteMethod: () => {
          return listGroupName({
            bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
            db_type: dbType,
          }).then((results) =>
            results.map((item) => ({
              label: item.name,
              value: item.id,
            })),
          );
        },
        remoteSearch: true,
        type: 'multiple',
      },
      {
        id: 'updater',
        name: t('更新人'),
        remoteMethod: (params: { defaultValue?: string; keyword?: string }) => {
          const requestParams = {};
          if (params.defaultValue) {
            Object.assign(requestParams, { exact_lookups: params.defaultValue });
          }
          if (params.keyword) {
            Object.assign(requestParams, { fuzzy_lookups: params.keyword });
          }

          return getUserList(requestParams).then((data) =>
            data.results.map((item) => ({
              label: `${item.username} (${item.display_name})`,
              value: item.username,
            })),
          );
        },
        remoteSearch: true,
        type: 'single',
      },
    ],
    (item) => item,
  ) as QuickSearchProps['data'];

  const handleFilterList = (tableOriginalData: MonitorPolicyModel[]) => {
    const localSearchValue = searchValue.value;

    if (Object.keys(localSearchValue).length === 0) {
      return tableOriginalData;
    }
    return tableOriginalData.filter((tableOriginalDataItem) => {
      // 匹配前去除所有空格，容忍策略名与输入之间的空格差异
      if (
        Object.prototype.hasOwnProperty.call(localSearchValue, 'name') &&
        !tableOriginalDataItem.name.replace(/\s+/g, '').includes(localSearchValue.name.replace(/\s+/g, ''))
      ) {
        return false;
      }
      if (
        Object.prototype.hasOwnProperty.call(localSearchValue, 'is_enabled') &&
        String(tableOriginalDataItem.is_enabled) !== localSearchValue.is_enabled
      ) {
        return false;
      }
      if (
        Object.prototype.hasOwnProperty.call(localSearchValue, 'updater') &&
        tableOriginalDataItem.updater !== localSearchValue.updater
      ) {
        return false;
      }

      if (isPlatform) {
        if (
          Object.prototype.hasOwnProperty.call(localSearchValue, 'id') &&
          tableOriginalDataItem.id !== Number(localSearchValue.id)
        ) {
          return false;
        }
      }

      if (!isPlatform) {
        if (Object.prototype.hasOwnProperty.call(localSearchValue, 'target_keyword')) {
          const keyword = localSearchValue.target_keyword;
          const tagCondition = tableOriginalDataItem.tag_conditions?.[0];
          const isMatched =
            tableOriginalDataItem.targets.some((target) =>
              target.rule.value.some((value) => value.includes(keyword)),
            ) ||
            (tableOriginalDataItem.target_summary ?? []).some((summary) => summary.includes(keyword)) ||
            Boolean(
              tagCondition &&
              (tagCondition.key.includes(keyword) || tagCondition.values.some((value) => value.includes(keyword))),
            );
          if (!isMatched) {
            return false;
          }
        }
        if (Object.prototype.hasOwnProperty.call(localSearchValue, 'target_level')) {
          const fileterMethodMap: Record<TargetLevelFilter, (item: MonitorPolicyModel) => boolean> = {
            [TargetLevelFilter.CUSTOM]: (item) => item.isCustom,
            [TargetLevelFilter.INNER]: (item) => item.isInnerReal || item.isInnerFake,
          };
          // parse-url 会把 URL 上的任意值原样回填（旧书签、手改 URL 都可能带非法值），
          // 只保留映射表里认识的取值；全部非法时该条件不参与过滤，避免列表被整表过滤成空
          const targetLevels = localSearchValue.target_level
            .split(',')
            .filter((targetLevel): targetLevel is TargetLevelFilter =>
              Object.prototype.hasOwnProperty.call(fileterMethodMap, targetLevel),
            );

          if (
            targetLevels.length > 0 &&
            targetLevels.every((targetLevel) => !fileterMethodMap[targetLevel](tableOriginalDataItem))
          ) {
            return false;
          }
        }
        if (
          Object.prototype.hasOwnProperty.call(localSearchValue, 'policy_type') &&
          tableOriginalDataItem.policyType !== localSearchValue.policy_type
        ) {
          return false;
        }
        if (Object.prototype.hasOwnProperty.call(localSearchValue, 'notify_groups')) {
          const notifyGroupIdMap = Object.fromEntries(
            localSearchValue.notify_groups.split(',').map((item) => [item, true]),
          );
          if (tableOriginalDataItem.notify_groups.every((notifyGroupId) => !notifyGroupIdMap[notifyGroupId])) {
            return false;
          }
        }
      }

      return true;
    });
  };

  const handleMergeSearchParams = (currentParams: Record<string, any>) => {
    const currentParamsCopy = { ...currentParams };
    const searchValueParams = searchValue.value;
    const quickSearchDataIds = quickSearchData.map((item) => item.id);

    const filteredParams = _.omitBy(
      currentParamsCopy,
      (value, key) => quickSearchDataIds.includes(key) && !Object.prototype.hasOwnProperty.call(searchValueParams, key),
    );

    return Object.assign({}, filteredParams, searchValueParams);
  };

  return {
    handleFilterList,
    handleMergeSearchParams,
    isSearching,
    quickSearchData,
    searchValue,
  };
};
