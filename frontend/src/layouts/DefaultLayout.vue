<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { DialogContent, DialogOverlay, DialogPortal, DialogRoot, DialogTitle } from 'reka-ui'
import { Menu, X } from 'lucide-vue-next'
import SidebarNav from '@/components/app/SidebarNav.vue'
import ThemeToggle from '@/components/app/ThemeToggle.vue'
import HealthPill from '@/components/app/HealthPill.vue'
import { useAuthStore } from '@/stores/auth'
import { useHealthStore } from '@/stores/health'

const route = useRoute()
const auth = useAuthStore()
const health = useHealthStore()
const mobileOpen = ref(false)

const pageTitle = computed(() =>
  typeof route.meta.title === 'string' ? route.meta.title : '工作台',
)
const isMockPreview = import.meta.env.MODE === 'mock'
const initial = computed(() => {
  const source = auth.user?.nickname || auth.user?.email || '?'
  return source.slice(0, 1).toUpperCase()
})

watch(
  () => route.fullPath,
  () => {
    mobileOpen.value = false
  },
)

onMounted(() => health.start())
onUnmounted(() => health.stop())
</script>

<template>
  <div class="min-h-screen bg-background text-foreground">
    <aside
      class="fixed inset-y-0 left-0 z-30 hidden w-64 border-r border-sidebar-border lg:block"
      aria-label="侧边栏"
    >
      <SidebarNav />
    </aside>

    <DialogRoot v-model:open="mobileOpen">
      <DialogPortal>
        <DialogOverlay
          class="fixed inset-0 z-40 bg-slate-950/45 backdrop-blur-[2px] data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:animate-in data-[state=open]:fade-in-0 lg:hidden"
        />
        <DialogContent
          class="fixed inset-y-0 left-0 z-50 h-full w-72 max-w-[85vw] border-r border-sidebar-border bg-sidebar p-0 shadow-2xl outline-none data-[state=closed]:animate-out data-[state=closed]:slide-out-to-left data-[state=open]:animate-in data-[state=open]:slide-in-from-left lg:hidden"
        >
          <DialogTitle class="sr-only">导航菜单</DialogTitle>
          <button
            type="button"
            class="absolute right-3 top-4 z-10 rounded-md p-1.5 text-muted-foreground hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            aria-label="关闭导航菜单"
            @click="mobileOpen = false"
          >
            <X class="h-4 w-4" aria-hidden="true" />
          </button>
          <SidebarNav @navigate="mobileOpen = false" />
        </DialogContent>
      </DialogPortal>
    </DialogRoot>

    <div class="lg:pl-64">
      <header
        class="sticky top-0 z-20 flex h-16 items-center gap-3 border-b bg-background/80 px-4 backdrop-blur-md sm:px-6"
      >
        <button
          type="button"
          class="inline-flex h-9 w-9 items-center justify-center rounded-lg border bg-card text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring lg:hidden"
          aria-label="打开导航菜单"
          @click="mobileOpen = true"
        >
          <Menu class="h-4 w-4" aria-hidden="true" />
        </button>

        <div class="min-w-0">
          <p class="text-[10px] font-medium uppercase tracking-[0.16em] text-muted-foreground">
            TaskForge
          </p>
          <h2 class="truncate text-sm font-semibold leading-tight">{{ pageTitle }}</h2>
        </div>

        <div class="ml-auto flex items-center gap-2 sm:gap-3">
          <span
            v-if="isMockPreview"
            class="hidden rounded-full border border-warning/30 bg-warning/10 px-2 py-1 text-[10px] font-medium text-amber-700 dark:text-amber-300 sm:inline-flex"
          >
            开发预览 · Mock 数据
          </span>
          <HealthPill />
          <ThemeToggle />
          <div class="hidden h-6 w-px bg-border sm:block" aria-hidden="true" />
          <div
            class="hidden h-8 w-8 items-center justify-center rounded-full bg-primary/10 text-xs font-semibold text-primary sm:flex"
            :title="auth.user?.email ?? '已登录用户'"
            :aria-label="`当前用户：${auth.user?.email ?? '已登录用户'}`"
          >
            {{ initial }}
          </div>
        </div>
      </header>

      <main class="mx-auto w-full max-w-[1440px] p-4 sm:p-6 xl:p-8">
        <RouterView v-slot="{ Component }">
          <Transition
            enter-active-class="transition duration-150 ease-out"
            enter-from-class="opacity-0 translate-y-1"
            enter-to-class="opacity-100 translate-y-0"
            mode="out-in"
          >
            <component :is="Component" :key="route.path" />
          </Transition>
        </RouterView>
      </main>
    </div>
  </div>
</template>
