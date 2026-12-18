<template>
  <div class="report-share">
    <IframeRender
      v-if="isHtml"
      :content="content" />
    <MarkdownRender
      v-else
      :content="content" />
    <BkButton
      v-if="content"
      class="report-share-download"
      @click="handleDownload()">
      {{ t('下载') }}
    </BkButton>
  </div>
  <Teleport to=".db-navigation-content-title">
    {{ title }}
  </Teleport>
</template>
<script setup lang="ts">
  import MarkdownIt from 'markdown-it';
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';
  import { useRoute } from 'vue-router';

  import { filterXss } from '@blueking/xss-filter';

  import { getReportShare } from '@services/source/dbReport';

  import { downloadText } from '@utils';

  import IframeRender from './components/IframeRender.vue';
  import MarkdownRender from './components/MarkdownRender.vue';

  const { t } = useI18n();
  const route = useRoute();
  const recordId = route.params.recordId as string;

  const { data: reportShare } = useRequest(getReportShare, {
    defaultParams: [
      {
        record_id: recordId,
      },
    ],
  });

  // 完整的 html 页面通过 iframe 隔离渲染，避免与宿主页面样式冲突且保留 html/head/body 结构
  const isHtml = computed(() => reportShare.value?.format === 'html');

  const content = computed(() => reportShare.value?.content ?? '');

  const title = computed(() => reportShare.value?.title || 'DBA 智能助手内容分享');

  // markdown 报告转成独立 html 文档再下载，样式只保证表格 / 代码块可读
  const buildMarkdownHtml = () => {
    // 与页面渲染一致地过滤：下载的文件在本地打开，内容里的脚本不应执行
    const body = filterXss(new MarkdownIt().render(content.value));
    // 标题里的 & < 不转义会截断 title 元素
    const safeTitle = title.value.replace(/&/g, '&amp;').replace(/</g, '&lt;');
    return [
      '<!DOCTYPE html>',
      '<html lang="zh-CN">',
      '<head>',
      '<meta charset="utf-8">',
      `<title>${safeTitle}</title>`,
      '<style>',
      'body { max-width: 960px; padding: 24px; margin: 0 auto; font-size: 14px; line-height: 1.6; color: #313238; }',
      'table { width: 100%; border-collapse: collapse; }',
      'th, td { padding: 8px; text-align: left; border: 1px solid #dcdee5; }',
      'pre { padding: 8px; overflow: auto; background-color: #f5f7fa; }',
      '</style>',
      '</head>',
      `<body>${body}</body>`,
      '</html>',
    ].join('');
  };

  // 独立文件没有 iframe 继承的页面编码，html 报告没声明 charset 时补上，否则本地打开中文可能乱码
  const withCharset = (html: string) =>
    /<meta[^>]+charset\s*=/i.test(html)
      ? html
      : html.replace(/<head[^>]*>/i, (head) => `${head}<meta charset="utf-8">`);

  const handleDownload = () => {
    // 文件名不能带路径分隔符等字符，先替换掉
    const filename = `${title.value.replace(/[\\/:*?"<>|]/g, '_').trim()}.html`;
    // html 报告本身是完整页面，原样保存
    downloadText(filename, isHtml.value ? withCharset(content.value) : buildMarkdownHtml());
  };
</script>
<style lang="postcss">
  .report-share {
    position: relative;

    .report-share-download {
      position: absolute;
      top: 16px;
      right: 24px;
      box-shadow: 0 2px 6px 0 rgb(0 0 0 / 10%);
    }
  }
</style>
