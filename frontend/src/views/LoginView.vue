<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  Activity,
  ArrowRight,
  Eye,
  EyeOff,
  Lock,
  Mail,
  RefreshCw,
  ShieldCheck,
  User,
  Workflow,
} from 'lucide-vue-next'
import { toast } from 'vue-sonner'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import AppLogo from '@/components/app/AppLogo.vue'
import ThemeToggle from '@/components/app/ThemeToggle.vue'
import { useAuthStore } from '@/stores/auth'
import { errorMessage, isForbidden } from '@/lib/errors'
import { safeRedirect } from '@/router'

const auth = useAuthStore()
const router = useRouter()
const route = useRoute()

type Mode = 'login' | 'register'
const mode = ref<Mode>('login')
const loading = ref(false)
const showPassword = ref(false)
const serverError = ref<string | null>(null)

const form = reactive({
  email: '',
  password: '',
  nickname: '',
})

const errors = reactive({
  email: '',
  password: '',
  nickname: '',
})

const submitLabel = computed(() => (mode.value === 'login' ? '登录' : '创建账户'))

const features = [
  { icon: Workflow, title: '计划驱动执行', description: '任务被拆解为可观察、可重规划的步骤。' },
  { icon: ShieldCheck, title: '高风险工具审批', description: '敏感操作先审批，再执行。' },
  { icon: Activity, title: '可靠事件与回放', description: '事件持久化到 PostgreSQL，可断点续传。' },
]

watch(mode, () => {
  serverError.value = null
  errors.email = ''
  errors.password = ''
  errors.nickname = ''
})

function validate(): boolean {
  errors.email = ''
  errors.password = ''
  errors.nickname = ''
  const email = form.email.trim()
  if (!email) {
    errors.email = '请输入邮箱。'
  } else if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
    errors.email = '邮箱格式不正确。'
  }
  if (!form.password) {
    errors.password = '请输入密码。'
  } else if (mode.value === 'register' && form.password.length < 8) {
    errors.password = '密码至少需要 8 个字符。'
  } else if (
    mode.value === 'register' &&
    (!/[A-Za-z]/.test(form.password) || !/\d/.test(form.password))
  ) {
    errors.password = '密码必须同时包含字母与数字。'
  }
  if (mode.value === 'register' && form.nickname.length > 100) {
    errors.nickname = '昵称不能超过 100 个字符。'
  }
  return !errors.email && !errors.password && !errors.nickname
}

async function onSubmit(): Promise<void> {
  serverError.value = null
  if (!validate()) {
    return
  }
  loading.value = true
  try {
    if (mode.value === 'register') {
      await auth.register({
        email: form.email.trim(),
        password: form.password,
        nickname: form.nickname.trim() || undefined,
      })
      toast.success('注册成功，请使用新账户登录。')
      mode.value = 'login'
      form.password = ''
      return
    }
    await auth.login(form.email.trim(), form.password)
    toast.success('登录成功。')
    await router.push(safeRedirect(route.query.redirect))
  } catch (cause) {
    if (mode.value === 'register' && isForbidden(cause)) {
      serverError.value = '当前环境已关闭公开注册，请联系管理员开通账号。'
    } else {
      serverError.value = errorMessage(
        cause,
        mode.value === 'login' ? '登录失败，请稍后重试。' : '注册失败，请稍后重试。',
      )
    }
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <main class="relative grid min-h-screen bg-background lg:grid-cols-[1.05fr_1fr]">
    <div class="absolute right-4 top-4 z-20 flex items-center gap-3">
      <ThemeToggle />
    </div>

    <section
      class="relative hidden overflow-hidden bg-slate-950 p-12 text-white lg:flex lg:flex-col lg:justify-between"
    >
      <div
        class="pointer-events-none absolute inset-0 opacity-90"
        style="
          background:
            radial-gradient(60% 55% at 20% 15%, rgba(99, 102, 241, 0.55) 0%, transparent 60%),
            radial-gradient(50% 45% at 85% 75%, rgba(14, 165, 233, 0.35) 0%, transparent 65%),
            radial-gradient(45% 40% at 70% 20%, rgba(168, 85, 247, 0.25) 0%, transparent 60%);
        "
        aria-hidden="true"
      />
      <div
        class="pointer-events-none absolute inset-0 opacity-[0.14]"
        style="
          background-image:
            linear-gradient(rgba(255, 255, 255, 0.5) 1px, transparent 1px),
            linear-gradient(90deg, rgba(255, 255, 255, 0.5) 1px, transparent 1px);
          background-size: 56px 56px;
        "
        aria-hidden="true"
      />

      <div class="relative">
        <AppLogo size="lg" />
      </div>

      <div class="relative max-w-md">
        <p class="mb-4 text-xs font-medium uppercase tracking-[0.2em] text-indigo-200/80">
          自主任务运营
        </p>
        <h1 class="text-balance text-4xl font-semibold leading-[1.15] tracking-tight">
          把复杂任务交给
          <span class="bg-gradient-to-r from-indigo-300 to-sky-300 bg-clip-text text-transparent">
            可观察的 Agent
          </span>
        </h1>
        <p class="mt-4 text-sm leading-relaxed text-slate-300">
          从目标到计划、工具调用与终态结果，每一步都有持久化记录，可审计、可恢复。
        </p>

        <ul class="mt-10 space-y-4">
          <li v-for="feature in features" :key="feature.title" class="flex items-start gap-3">
            <div
              class="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-white/10 ring-1 ring-white/15"
            >
              <component :is="feature.icon" class="h-4 w-4 text-indigo-200" aria-hidden="true" />
            </div>
            <div>
              <p class="text-sm font-medium">{{ feature.title }}</p>
              <p class="mt-0.5 text-xs leading-relaxed text-slate-400">{{ feature.description }}</p>
            </div>
          </li>
        </ul>
      </div>

      <div class="relative flex items-center gap-2 text-[11px] text-slate-400">
        <span class="h-1.5 w-1.5 rounded-full bg-emerald-400" aria-hidden="true" />
        Phase 02 · 单主 Agent · PostgreSQL 持久化事件
      </div>
    </section>

    <section class="flex items-center justify-center px-4 py-16 sm:px-8">
      <div class="w-full max-w-md">
        <div class="mb-8 lg:hidden">
          <AppLogo />
          <p class="mt-2 text-xs text-muted-foreground">登录后查看任务与 Agent 执行记录。</p>
        </div>

        <div class="rounded-2xl border bg-card p-6 shadow-card sm:p-8">
          <div class="mb-6">
            <h2 class="text-xl font-semibold tracking-tight">
              {{ mode === 'login' ? '欢迎回来' : '创建账户' }}
            </h2>
            <p class="mt-1 text-sm text-muted-foreground">
              {{ mode === 'login' ? '登录后进入任务工作台。' : '注册一个账户，开始编排任务。' }}
            </p>
          </div>

          <div
            class="mb-6 grid grid-cols-2 gap-1 rounded-lg bg-muted p-1"
            role="tablist"
            aria-label="登录或注册"
          >
            <button
              v-for="option in ['login', 'register'] as const"
              :key="option"
              type="button"
              role="tab"
              :aria-selected="mode === option"
              :class="[
                'rounded-md px-3 py-1.5 text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                mode === option
                  ? 'bg-background text-foreground shadow-sm'
                  : 'text-muted-foreground hover:text-foreground',
              ]"
              @click="mode = option"
            >
              {{ option === 'login' ? '登录' : '注册' }}
            </button>
          </div>

          <form class="space-y-4" novalidate @submit.prevent="onSubmit">
            <div class="space-y-1.5">
              <label for="email" class="text-sm font-medium">邮箱</label>
              <div class="relative">
                <Mail
                  class="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground"
                  aria-hidden="true"
                />
                <Input
                  id="email"
                  v-model="form.email"
                  type="email"
                  class="pl-9"
                  autocomplete="email"
                  placeholder="you@example.com"
                  :aria-invalid="Boolean(errors.email)"
                  aria-describedby="email-error"
                />
              </div>
              <p v-if="errors.email" id="email-error" class="text-xs text-destructive">
                {{ errors.email }}
              </p>
            </div>

            <div class="space-y-1.5">
              <label for="password" class="text-sm font-medium">密码</label>
              <div class="relative">
                <Lock
                  class="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground"
                  aria-hidden="true"
                />
                <Input
                  id="password"
                  v-model="form.password"
                  :type="showPassword ? 'text' : 'password'"
                  class="pl-9 pr-10"
                  :autocomplete="mode === 'login' ? 'current-password' : 'new-password'"
                  placeholder="请输入密码"
                  :aria-invalid="Boolean(errors.password)"
                  aria-describedby="password-error password-hint"
                />
                <button
                  type="button"
                  class="absolute right-2 top-1/2 -translate-y-1/2 rounded-md p-1 text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  :aria-label="showPassword ? '隐藏密码' : '显示密码'"
                  @click="showPassword = !showPassword"
                >
                  <EyeOff v-if="showPassword" class="h-4 w-4" aria-hidden="true" />
                  <Eye v-else class="h-4 w-4" aria-hidden="true" />
                </button>
              </div>
              <p v-if="errors.password" id="password-error" class="text-xs text-destructive">
                {{ errors.password }}
              </p>
              <p
                v-else-if="mode === 'register'"
                id="password-hint"
                class="text-[11px] text-muted-foreground"
              >
                至少 8 个字符，且同时包含字母与数字。
              </p>
            </div>

            <div v-if="mode === 'register'" class="space-y-1.5">
              <label for="nickname" class="text-sm font-medium">
                昵称 <span class="font-normal text-muted-foreground">（可选）</span>
              </label>
              <div class="relative">
                <User
                  class="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground"
                  aria-hidden="true"
                />
                <Input
                  id="nickname"
                  v-model="form.nickname"
                  class="pl-9"
                  autocomplete="nickname"
                  maxlength="100"
                  placeholder="如何称呼你"
                  :aria-invalid="Boolean(errors.nickname)"
                />
              </div>
              <p v-if="errors.nickname" class="text-xs text-destructive">{{ errors.nickname }}</p>
            </div>

            <div
              v-if="serverError"
              class="rounded-lg border border-destructive/25 bg-destructive/5 px-3 py-2 text-xs text-destructive"
              role="alert"
            >
              {{ serverError }}
            </div>

            <Button type="submit" class="w-full" size="lg" :loading="loading">
              {{ submitLabel }}
              <ArrowRight v-if="!loading" class="h-4 w-4" aria-hidden="true" />
            </Button>
          </form>

          <p class="mt-5 text-center text-[11px] leading-relaxed text-muted-foreground">
            会话令牌仅保存在当前页面内存中，刷新页面后需重新登录。
          </p>

          <div class="mt-5 grid gap-2 border-t pt-4 sm:grid-cols-3">
            <div class="flex items-center gap-1.5 text-[10px] text-muted-foreground">
              <ShieldCheck
                class="h-3 w-3 shrink-0 text-success dark:text-emerald-300"
                aria-hidden="true"
              />
              Token 仅存内存
            </div>
            <div class="flex items-center gap-1.5 text-[10px] text-muted-foreground">
              <RefreshCw class="h-3 w-3 shrink-0 text-info" aria-hidden="true" />
              单飞刷新
            </div>
            <div class="flex items-center gap-1.5 text-[10px] text-muted-foreground">
              <Lock class="h-3 w-3 shrink-0 text-primary" aria-hidden="true" />
              安全站内跳转
            </div>
          </div>
        </div>

        <p class="mt-6 text-center text-[11px] text-muted-foreground">
          TaskForge AI · Phase 02 · 自主任务执行 Agent
        </p>
      </div>
    </section>
  </main>
</template>
