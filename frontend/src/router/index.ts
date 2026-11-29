import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'
import { useAuthStore } from '@/stores/auth'

const routes: RouteRecordRaw[] = [
  {
    path: '/login',
    name: 'login',
    component: () => import('@/views/LoginView.vue'),
    meta: { public: true, title: '登录' },
  },
  {
    path: '/',
    component: () => import('@/layouts/DefaultLayout.vue'),
    children: [
      {
        path: '',
        name: 'home',
        component: () => import('@/views/HomeView.vue'),
        meta: { title: '工作台' },
      },
      {
        path: 'tasks',
        name: 'tasks',
        component: () => import('@/views/TaskList.vue'),
        meta: { title: '任务管理' },
      },
      {
        path: 'tasks/:taskId',
        name: 'task-detail',
        component: () => import('@/views/TaskDetailView.vue'),
        meta: { title: '任务详情' },
      },
      {
        path: 'tasks/:taskId/runs/:runId',
        name: 'task-run',
        component: () => import('@/views/TaskDetailView.vue'),
        meta: { title: '任务详情' },
      },
      {
        path: 'approvals',
        name: 'approvals',
        component: () => import('@/views/PlaceholderView.vue'),
        meta: {
          title: '人工审批',
          description: '审批列表、风险详情与批准/拒绝操作将在后续批次交付。',
        },
      },
      {
        path: 'agents',
        name: 'agents',
        component: () => import('@/views/PlaceholderView.vue'),
        meta: {
          title: 'Agent 引擎',
          description: '规划、工具调用与运行追踪的可视化将在后续批次交付。',
        },
      },
      {
        path: 'knowledge',
        name: 'knowledge',
        component: () => import('@/views/PlaceholderView.vue'),
        meta: {
          title: '知识库',
          description: '当前后端尚未提供文档上传、切片与检索接口。',
        },
      },
      {
        path: 'logs',
        name: 'logs',
        component: () => import('@/views/ExecutionLogView.vue'),
        meta: { title: '执行日志' },
      },
    ],
  },
  {
    path: '/:pathMatch(.*)*',
    redirect: '/',
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
  scrollBehavior() {
    return { top: 0 }
  },
})

/** 仅允许站内绝对路径，避免 open redirect。 */
export function safeRedirect(value: unknown): string {
  if (typeof value !== 'string') {
    return '/'
  }
  if (!value.startsWith('/') || value.startsWith('//') || value.startsWith('/login')) {
    return '/'
  }
  return value
}

router.beforeEach((to) => {
  const auth = useAuthStore()
  if (!to.meta.public && !auth.isAuthenticated) {
    return { name: 'login', query: { redirect: to.fullPath } }
  }
  if (to.name === 'login' && auth.isAuthenticated) {
    return { name: 'home' }
  }
  return true
})

router.afterEach((to) => {
  const title = typeof to.meta.title === 'string' ? to.meta.title : null
  document.title = title ? `${title} · TaskForge AI` : 'TaskForge AI'
})

export default router
