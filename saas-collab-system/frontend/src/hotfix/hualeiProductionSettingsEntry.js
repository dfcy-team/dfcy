import { createApp } from 'vue';
import HualeiProductionSettings from '../components/HualeiProductionSettings.vue';

export function mountHualeiProductionSettings(element, requestApi) {
  if (!(element instanceof Element)) throw new TypeError('A mount element is required.');
  if (typeof requestApi !== 'function') throw new TypeError('The authenticated request API is required.');
  const app = createApp(HualeiProductionSettings, { requestApi });
  app.mount(element);
  return () => app.unmount();
}
