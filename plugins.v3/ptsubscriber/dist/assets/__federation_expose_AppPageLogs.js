import { importShared } from './__federation_fn_import.js?v=1.5.72';
// 带版本号，避免升级后浏览器仍用缓存的旧 ui.js
import { mountUI } from './ui.js?v=1.5.72';

const Vue = await importShared('vue');
const { h, ref, onMounted, onBeforeUnmount } = Vue;

// 左侧导航「运行记录」入口的专用组件。
// MP 加载 nav_key=logs 时优先找 ./AppPageLogs；独立一页只渲染运行记录
// （下载中 / 待入库 / 已下载资源），不用先点进插件页再切 tab。
const _sfc_main = {
  __name: 'PtSubscriberAppPageLogs',
  props: {
    api: { type: Object, default: () => ({}) },
    pluginId: { type: String, default: 'PtSubscriber' },
    navKey: { type: String, default: 'logs' },
  },
  emits: ['action'],
  setup(props) {
    const host = ref(null);
    let dispose = null;
    onMounted(() => {
      if (!host.value) return;
      try {
        dispose = mountUI(host.value, props.api, { mode: 'logs' });
      } catch (err) {
        host.value.textContent = '界面初始化失败：' + (err && err.message ? err.message : String(err));
      }
    });
    onBeforeUnmount(() => {
      if (typeof dispose === 'function') {
        try { dispose(); } catch (_) { /* noop */ }
      }
    });
    return () => h('div', { ref: host, class: 'pts-root' });
  },
};

export { _sfc_main as default };
