<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { ArrowLeft, Construction, Sparkles } from 'lucide-vue-next'
import { Card, CardContent } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import PageHeader from '@/components/app/PageHeader.vue'

const route = useRoute()
const title = computed(() => (typeof route.meta.title === 'string' ? route.meta.title : '功能预览'))
const description = computed(() =>
  typeof route.meta.description === 'string'
    ? route.meta.description
    : '该模块尚未在当前批次交付。',
)
</script>

<template>
  <div class="space-y-6">
    <PageHeader eyebrow="后续批次" :title="title" :description="description" />

    <Card>
      <CardContent class="flex flex-col items-center px-6 py-16 text-center">
        <div
          class="mb-4 flex h-14 w-14 items-center justify-center rounded-2xl bg-primary/10 text-primary"
        >
          <Construction class="h-7 w-7" aria-hidden="true" />
        </div>
        <Badge variant="muted" class="mb-3">尚未交付</Badge>
        <h2 class="text-lg font-semibold">{{ title }}模块暂未开放</h2>
        <p class="mt-2 max-w-md text-sm leading-relaxed text-muted-foreground">
          本页面仅作为导航占位。当前批次聚焦工作台、任务列表与主题系统，不包含该模块的接口调用或交互。
        </p>
        <div class="mt-6 flex items-center gap-2 text-[11px] text-muted-foreground">
          <Sparkles class="h-3.5 w-3.5" aria-hidden="true" />
          Batch 04-C-1 · 无演示数据
        </div>
        <RouterLink
          to="/"
          class="mt-6 inline-flex items-center gap-1.5 rounded-lg border bg-background px-3 py-2 text-sm font-medium shadow-sm hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <ArrowLeft class="h-4 w-4" aria-hidden="true" />
          返回工作台
        </RouterLink>
      </CardContent>
    </Card>
  </div>
</template>
