import { build } from 'vite';
import vue from '@vitejs/plugin-vue';
import { fileURLToPath } from 'node:url';
const frontend=fileURLToPath(new URL('../',import.meta.url));
const output=fileURLToPath(new URL('../../../../../artifacts/sdk-wms-production-20261203/settings-completion/library/',import.meta.url));
await build({configFile:false,root:frontend,plugins:[vue()],define:{'process.env.NODE_ENV':JSON.stringify('production'),__VUE_OPTIONS_API__:'true',__VUE_PROD_DEVTOOLS__:'false',__VUE_PROD_HYDRATION_MISMATCH_DETAILS__:'false'},build:{outDir:output,emptyOutDir:true,minify:'esbuild',lib:{entry:fileURLToPath(new URL('../src/hotfix/hualeiProductionSettingsEntry.js',import.meta.url)),formats:['es'],fileName:'hualei-production-settings-core'},rollupOptions:{output:{inlineDynamicImports:true}}}});
