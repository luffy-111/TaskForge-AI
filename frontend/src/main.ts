import { createApp } from 'vue'
import { createPinia } from 'pinia'
import { toast } from 'vue-sonner'
import 'vue-sonner/style.css'
import './assets/main.css'
import App from './App.vue'
import router from './router'
import { configureHttp } from '@/api/client'
import { useAuthStore } from '@/stores/auth'
import { useThemeStore } from '@/stores/theme'

const app = createApp(App)
const pinia = createPinia()

app.use(pinia)
app.use(router)

const auth = useAuthStore(pinia)
const theme = useThemeStore(pinia)
theme.init()

configureHttp({
  getAccessToken: () => auth.accessToken,
  refreshSession: () => auth.refreshSession(),
  onAuthFailure: () => {
    const wasAuthenticated = auth.isAuthenticated
    auth.clear()
    if (wasAuthenticated) {
      toast.error('登录状态已失效，请重新登录。')
    }
    const current = router.currentRoute.value
    if (current.name !== 'login') {
      void router.push({
        name: 'login',
        query: { redirect: current.fullPath },
      })
    }
  },
  onError: (message) => {
    toast.error(message)
  },
})

app.mount('#app')
