import { createRequire } from 'node:module'
import { resolve, dirname } from 'node:path'
import { pathToFileURL, fileURLToPath } from 'node:url'
const out=dirname(fileURLToPath(import.meta.url)), root=resolve(process.env.R19_FRONTEND)
const req=createRequire(resolve(root,'package.json'))
const {build}=await import(pathToFileURL(req.resolve('vite')))
const vue=req('@vitejs/plugin-vue')
await build({root,configFile:false,envFile:false,publicDir:false,define:{'import.meta.env.VITE_USE_MOCK':'"false"','import.meta.env.VITE_API_BASE_URL':'""'},plugins:[{
 name:'offline-isolation',enforce:'pre',
 resolveId(id){if(id==='isolated-entry')return resolve(root,'src/isolated-entry.js')},
 load(id){if(id.endsWith('/AftersalesDecisions.vue'))return req('node:fs').readFileSync(resolve(process.env.R19_VUE,'AftersalesDecisions.vue'),'utf8');if(id.endsWith('/AftersalesRequests.vue'))return req('node:fs').readFileSync(resolve(process.env.R19_VUE,'AftersalesRequests.vue'),'utf8');if(id.endsWith('/OrderAftersales.vue'))return req('node:fs').readFileSync(resolve(process.env.R19_VUE,'OrderAftersales.vue'),'utf8');
 if(id.endsWith('isolated-entry.js'))return `import {createApp} from 'vue';import {createPinia} from 'pinia';import {useAuthStore} from './stores/auth';import EP from 'element-plus';import 'element-plus/dist/index.css';import View from './views/sales-management/SalesReturnList.vue';
 const pinia=createPinia();const app=createApp(View).use(pinia).use(EP);const auth=useAuthStore(pinia);const permissions=['sales_management.returns.view'];if(window.testMode!='reader')permissions.push('sales_management.aftersales.manage');if(['shopee','lazada','tiktok'].includes(window.testMode))permissions.push('sales_management.aftersales.decide');auth.setCurrentUser({user_type:'internal',permissions,action_permission_codes:permissions});app.mount('#app')`
 }
}, vue()],build:{outDir:resolve(process.env.R19_TEST_UI),emptyOutDir:false,reportCompressedSize:false,minify:false,rollupOptions:{input:'isolated-entry',output:{entryFileNames:'test.js',assetFileNames:'[name][extname]'}}}})
