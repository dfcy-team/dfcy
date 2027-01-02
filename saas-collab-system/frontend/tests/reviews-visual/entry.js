import { createApp } from 'vue'
import { createRouter, createWebHistory } from 'vue-router'
import { pinia } from '../../src/stores'
import { useAuthStore } from '../../src/stores/auth'
import MainLayout from '../../src/layouts/MainLayout.vue'
import App from '../../src/App.vue'
import SalesReviews from '../../src/views/sales-management/SalesReviews.vue'
import 'element-plus/theme-chalk/base.css'
import '../../src/styles.css'

const app = createApp(App)
app.use(pinia)
const auth = useAuthStore(pinia)
auth.currentUser = { username: 'Visual QA', user_type: 'internal', is_superuser: true }
auth.initialized = true
const path = '/sales-management/reviews'
const router = createRouter({
  history: createWebHistory(),
  routes: [{ path: '/', component: MainLayout, children: [{ path, component: SalesReviews, meta: { title: '评论管理' } }] }]
})
app.use(router)
router.isReady().then(() => app.mount('#app'))
