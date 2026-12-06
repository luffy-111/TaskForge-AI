<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Clock3, KeyRound, LogOut, Sparkles } from 'lucide-vue-next'
import { toast } from 'vue-sonner'
import { NAV_ITEMS } from '@/lib/labels'
import { useAuthStore } from '@/stores/auth'
import AppLogo from '@/components/app/AppLogo.vue'
import PasswordChangeDialog from '@/components/app/PasswordChangeDialog.vue'

const emit = defineEmits<{
  navigate: []
}>()

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const passwordOpen = ref(false)

function isActive(path: string): boolean {
  if (path === '/') {
    return route.path === '/'
  }
  return route.path === path || route.path.startsWith(`${path}/`)
}

const initial = computed(() => {
  const source = auth.user?.nickname || auth.user?.email || '?'
  return source.slice(0, 1).toUpperCase()
})

async function onLogout(): Promise<void> {
  const result = await auth.logout()
  // 迟到结果不得作用于退出期间新建立的登录会话。
  if (auth.isAuthenticated) {
    return
  }
  if (result.serverRevoked) {
    toast.success('已退出登录。')
  } else {
    toast.warning('本地已退出，服务端会话撤销未确认。')
  }
  await router.push({ name: 'login' })
}
</script>

<template>
  <div class="flex h-full min-h-0 flex-col bg-sidebar text-sidebar-foreground">
    <div class="flex h-16 items-center border-b border-sidebar-border px-5">
      <AppLogo />
    </div>

    <nav class="flex-1 space-y-1 overflow-y-auto px-3 py-4" aria-label="主导航">
      <RouterLink
        v-for="item in NAV_ITEMS"
        :key="item.name"
        :to="item.to"
        :aria-current="isActive(item.to) ? 'page' : undefined"
        :class="[
          'group flex items-center gap-3 rounded-lg px-3 py-2 text-sm transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sidebar-ring',
          isActive(item.to)
            ? 'bg-sidebar-accent font-medium text-sidebar-accent-foreground'
            : 'text-muted-foreground hover:bg-sidebar-accent/60 hover:text-sidebar-foreground',
        ]"
        @click="emit('navigate')"
      >
        <component :is="item.icon" class="h-4 w-4 shrink-0" aria-hidden="true" />
        <span class="truncate">{{ item.label }}</span>
        <span
          v-if="!item.available"
          class="ml-auto inline-flex items-center gap-1 rounded-full border border-border bg-background/60 px-1.5 py-0.5 text-[9px] text-muted-foreground"
        >
          <Clock3 class="h-2.5 w-2.5" aria-hidden="true" />
          {{ item.hint }}
        </span>
      </RouterLink>
    </nav>

    <div class="border-t border-sidebar-border p-3">
      <div class="rounded-lg bg-sidebar-accent/40 p-3">
        <div class="flex items-center gap-2.5">
          <div
            class="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-primary/10 text-xs font-semibold text-primary"
            aria-hidden="true"
          >
            {{ initial }}
          </div>
          <div class="min-w-0 flex-1">
            <p class="truncate text-xs font-medium">
              {{ auth.user?.nickname || auth.user?.email || '已登录用户' }}
            </p>
            <p class="truncate text-[10px] text-muted-foreground">
              {{ auth.user?.email ?? '会话仅保存在内存中' }}
            </p>
          </div>
          <button
            type="button"
            class="rounded-md p-1.5 text-muted-foreground transition-colors hover:bg-background hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            aria-label="修改密码"
            title="修改密码"
            @click="passwordOpen = true"
          >
            <KeyRound class="h-3.5 w-3.5" aria-hidden="true" />
          </button>
          <button
            type="button"
            class="rounded-md p-1.5 text-muted-foreground transition-colors hover:bg-background hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            aria-label="退出登录"
            title="退出登录"
            @click="onLogout"
          >
            <LogOut class="h-3.5 w-3.5" aria-hidden="true" />
          </button>
        </div>
      </div>
      <p class="mt-3 flex items-center gap-1.5 px-1 text-[10px] text-muted-foreground">
        <Sparkles class="h-3 w-3" aria-hidden="true" />
        实时执行 · 人工审批
      </p>
    </div>

    <PasswordChangeDialog v-model:open="passwordOpen" />
  </div>
</template>
