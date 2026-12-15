<template>
  <div class="operate-item">
    <div class="operate-item-inner">
      <DbSelect
        v-model="localValue"
        :filter-option="handleSearch"
        filterable
        :input-search="false"
        :popover-min-width="400"
        :search-placeholder="t('请输入搜索（国家，城市，简称）')"
        @change="handleChange">
        <template #trigger>
          <div
            class="timezone-picker-trigger"
            @click="() => (isActive = !isActive)">
            <DbIcon
              class="operate-icon timezone-picker-prefix"
              type="bk-dbm-icon db-icon-time" />
            <div
              v-bk-tooltips="{
                content: `${isBrowserTimezone ? t('浏览器时区') : ''} ${selected.label}`,
              }">
              {{ selected.utc }}
            </div>
            <DbIcon
              class="operate-icon timezone-picker-append"
              :class="{
                'db-icon-up': isActive,
              }"
              type="bk-dbm-icon db-icon-down-big" />
          </div>
        </template>
        <template v-for="group in timezoneData">
          <template v-if="group.label.length < 1">
            <DbOption
              v-for="item in group.options"
              v-bind="item"
              :id="item.label"
              :key="item.label"
              :name="item.label">
              <div
                class="timezone-picker-option"
                :class="{
                  'timezone-picker-option-selected': item.label === localValue,
                }">
                <span class="option-name">{{ isBrowserTimeZoneMatched ? t('浏览器时区') : '' }} {{ item.label }}</span>
                <span
                  v-overflow-tips
                  class="option-country">
                  {{ item.country }}, {{ item.abbreviation }}
                </span>
                <span class="option-utc">{{ item.utc }}</span>
              </div>
            </DbOption>
          </template>
          <template v-else>
            <DbOptionGroup
              v-if="group.options.length"
              :key="group.label"
              :label="group.label">
              <DbOption
                v-for="item in group.options"
                v-bind="item"
                :id="item.label"
                :key="item.label"
                :name="item.label">
                <div
                  class="timezone-picker-option"
                  :class="{
                    'timezone-picker-option-selected': item.label === localValue,
                  }">
                  <span class="option-name">{{ item.label }}</span>
                  <span
                    v-overflow-tips
                    class="option-country">
                    {{ item.country }}, {{ item.abbreviation }}
                  </span>
                  <span class="option-utc">{{ item.utc }}</span>
                </div>
              </DbOption>
            </DbOptionGroup>
          </template>
        </template>
      </DbSelect>
    </div>
  </div>
</template>
<script lang="ts" setup>
  import dayjs from 'dayjs';
  import { useI18n } from 'vue-i18n';

  import { encodeRegexp } from '@utils';

  import timezoneList from './list';

  interface TimezoneItem {
    abbreviation: string;
    country: string;
    countryCode: string;
    label: string;
    utc: string;
  }

  interface TimeZoneGroup {
    label: string;
    options: TimezoneItem[];
  }

  const modelValue = defineModel<string>({
    required: true,
  });

  const { t } = useI18n();

  const getTimezoneInfo = (searchIndex: string) => {
    const list = searchIndex.split('|');
    return {
      abbreviation: list[1].toLocaleUpperCase(),
      country: (list[3] || '').replace(/(\b\w)/g, (v) => v.toLocaleUpperCase()),
      countryCode: list[4] || '',
      utc: list[2].toLocaleUpperCase(),
    };
  };

  const browserTimeZone = dayjs.tz.guess();
  // 浏览器时区是否在内置表里；不在时（如 UTC、Etc/UTC 等别名）首项回退为 Asia/Shanghai，与父组件默认值 +08:00 一致，
  // 否则下方 timezoneDetails[0].options[0] 取不到值，组件在 setup 阶段抛错
  const isBrowserTimeZoneMatched = timezoneList.some((group) =>
    group.options.some((option) => option.value === browserTimeZone),
  );

  const getTimezoneDetails = () => {
    const defaultTimeZone = isBrowserTimeZoneMatched ? browserTimeZone : 'Asia/Shanghai';
    const defaultTimezoneList: TimezoneItem[] = [];
    const list: TimeZoneGroup[] = timezoneList.map((group) => ({
      label: group.label,
      options: group.options.map((option) => {
        const info = {
          ...option,
          ...getTimezoneInfo(option.searchIndex),
        };
        if (option.value === defaultTimeZone) {
          defaultTimezoneList.push({
            ...option,
            ...info,
            label: info.label,
          });
        }
        return info;
      }),
    }));
    list.unshift({
      label: '',
      options: defaultTimezoneList,
    });
    return list;
  };

  const timezoneDetails = getTimezoneDetails();

  const localValue = ref(timezoneDetails[0].options[0].label);
  const selected = ref<TimezoneItem>(timezoneDetails[0].options[0]);

  /** 时区项的 utc（如 UTC+08:00）转换为后端 options.timezone 需要的偏移量格式 */
  const getOffset = (info: TimezoneItem) => info.utc.substring(3) || '+00:00';

  // 初值以界面显示的默认时区为准回写父组件，避免非 +08:00 浏览器下显示时区与实际会话时区不一致
  modelValue.value = getOffset(selected.value);

  const timezoneData = shallowRef(timezoneDetails);

  const isActive = ref(false);

  const isBrowserTimezone = computed(
    () => isBrowserTimeZoneMatched && selected.value?.label === timezoneData.value[0].options[0]?.label,
  );

  const getTimezoneInfoByValue = (value: string) =>
    timezoneDetails.flatMap((group) => group.options).find((option) => option.label === value);

  const handleSearch = (keyword: string, timezone: TimezoneItem) => {
    const searchKey = new RegExp(encodeRegexp(keyword.toLowerCase()), 'i');
    return (
      searchKey.test(timezone.label?.toLowerCase()) ||
      searchKey.test(timezone.country?.toLowerCase()) ||
      searchKey.test(timezone.abbreviation?.toLowerCase()) ||
      searchKey.test(timezone.utc?.toLowerCase())
    );
  };

  const handleChange = (val: string) => {
    const info = getTimezoneInfoByValue(val);
    // 匹配不到时保持原选择，避免读 undefined 抛错
    if (!info) {
      return;
    }
    localValue.value = val;
    selected.value = info;
    modelValue.value = getOffset(info);
  };
</script>
<style lang="less" scoped>
  .timezone-picker-trigger {
    position: relative;
    display: flex;
    width: 114px;
    height: 28px;
    align-items: center;
    justify-content: center;

    .timezone-picker-prefix,
    .timezone-picker-append {
      position: absolute;
    }

    .timezone-picker-prefix {
      left: 0;
    }

    .timezone-picker-append {
      right: 0;
    }

    .db-icon-up {
      transform: rotate(180deg);
      transition: all 0.2s;
    }
  }

  .timezone-picker-option {
    display: flex;
    align-items: center;
    width: 100%;
    color: #63656e;

    .option-name {
      flex: 1;
    }

    .option-country {
      width: 100%;
      margin-left: 6px;
      overflow: hidden;
      color: #999;
      text-overflow: ellipsis;
      white-space: nowrap;
    }

    .option-utc {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      height: 20px;
      padding: 0 8px;
      background: #f0f1f5;
      border-radius: 2px;
    }
  }

  .timezone-picker-option-selected {
    color: #3a84ff;

    .option-country {
      color: #699df4;
    }

    .option-utc {
      color: white;
      background-color: #699df4;
    }
  }
</style>
