import { createApp } from 'vue'
import { createPinia } from 'pinia'
import ElementPlus from 'element-plus'
import 'element-plus/dist/index.css'
import App from './App.vue'
import router from './router'
import { configureHttp } from '@/api/client'
import { useAuthStore } from '@/stores/auth'

const app = createApp(App)
const pinia = createPinia()

app.use(pinia)
app.use(ElementPlus)
app.use(router)

const auth = useAuthStore(pinia)
configureHttp({
  getAccessToken: () => auth.accessToken,
  onUnauthorized: () => {
    auth.clear()
    void router.push({ name: 'login' })
  },
})

app.mount('#app')