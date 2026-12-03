import type { Preview } from '@storybook/vue3'
import { setup } from "@storybook/vue3";

import '@fontsource-variable/montserrat'
import '@fontsource/fira-mono'
import '../src/assets/index.css';

const preview: Preview = {
  parameters: {
    controls: {
      matchers: {
        color: /(background|color)$/i,
        date: /Date$/i
      }
    },
    a11y: {
      // Scope axe-core to the story root and skip document-level best-practice
      // rules that don't apply to isolated component previews.
      context: '#storybook-root',
      config: {
        rules: [
          { id: 'landmark-one-main', enabled: false },
          { id: 'page-has-heading-one', enabled: false }
        ]
      }
    }
  }
}

import {i18n} from "../src/lib/i18n";
import {createMemoryHistory, createRouter} from "vue-router";
import { VueQueryPlugin } from "@tanstack/vue-query";

// Stories rendering router-aware components need a router instance
const router = createRouter({
  history: createMemoryHistory(),
  routes: [{ path: '/:pathMatch(.*)*', component: { template: '<div />' } }]
});

setup((app) => {
  app.use(i18n);
  app.use(router);
  app.use(VueQueryPlugin);
});

export default preview
