<script setup lang="ts">
import { ArrowRight, ListTodo, Plus } from 'lucide-vue-next'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import StatusBadge from '@/components/app/StatusBadge.vue'
import EmptyState from '@/components/app/EmptyState.vue'
import { formatDateTime } from '@/lib/format'
import type { TaskListItem } from '@/types/api'

defineProps<{
  tasks: TaskListItem[]
  loading: boolean
}>()

defineEmits<{
  create: []
}>()

function shortId(id: string): string {
  return id.slice(0, 8)
}
</script>

<template>
  <Card>
    <CardHeader class="flex flex-row items-center justify-between space-y-0 border-b bg-muted/30">
      <div class="space-y-1">
        <CardTitle class="flex items-center gap-2 text-sm">
          <ListTodo class="h-4 w-4 text-primary" aria-hidden="true" />
          最近任务
        </CardTitle>
        <p class="text-xs text-muted-foreground">按创建时间倒序展示最近 6 条任务</p>
      </div>
      <RouterLink
        to="/tasks"
        class="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs font-medium text-primary hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        查看全部
        <ArrowRight class="h-3.5 w-3.5" aria-hidden="true" />
      </RouterLink>
    </CardHeader>

    <CardContent class="pt-4">
      <div v-if="loading" class="space-y-3">
        <div v-for="index in 4" :key="index" class="flex items-center gap-3">
          <Skeleton class="h-9 w-9 rounded-lg" />
          <div class="flex-1 space-y-1.5">
            <Skeleton class="h-3.5 w-2/3" />
            <Skeleton class="h-3 w-24" />
          </div>
        </div>
      </div>

      <EmptyState
        v-else-if="tasks.length === 0"
        :icon="ListTodo"
        title="还没有任务"
        description="创建第一个任务，观察 Agent 从目标到结果的执行过程。"
      >
        <template #action>
          <Button size="sm" @click="$emit('create')">
            <Plus class="h-4 w-4" aria-hidden="true" />
            新建任务
          </Button>
        </template>
      </EmptyState>

      <ul v-else class="divide-y">
        <li v-for="task in tasks" :key="task.id">
          <RouterLink
            :to="{ name: 'task-detail', params: { taskId: task.id } }"
            class="flex flex-wrap items-center gap-x-3 gap-y-2 py-3 transition-colors first:pt-0 last:pb-0 hover:bg-muted/30 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
            :aria-label="`查看任务详情：${task.objective}`"
          >
            <div
              class="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-muted text-muted-foreground"
            >
              <ListTodo class="h-4 w-4" aria-hidden="true" />
            </div>
            <div class="min-w-0 flex-1">
              <p
                class="line-clamp-2 text-sm font-medium leading-snug sm:line-clamp-1"
                :title="task.objective"
              >
                {{ task.objective }}
              </p>
              <p class="mt-0.5 text-[11px] text-muted-foreground">
                <span class="font-mono">#{{ shortId(task.id) }}</span>
                <span class="mx-1.5">·</span>
                {{ formatDateTime(task.created_at) }}
              </p>
            </div>
            <StatusBadge :status="task.status" kind="task" class="shrink-0" />
          </RouterLink>
        </li>
      </ul>
    </CardContent>
  </Card>
</template>
