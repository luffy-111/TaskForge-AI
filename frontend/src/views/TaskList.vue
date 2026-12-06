<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { CircleAlert, ListTodo, Plus, RefreshCw, SearchX, Trash2, XCircle } from 'lucide-vue-next'
import { toast } from 'vue-sonner'
import PageHeader from '@/components/app/PageHeader.vue'
import StatusBadge from '@/components/app/StatusBadge.vue'
import TaskCreateDialog from '@/components/app/TaskCreateDialog.vue'
import ConversationManageDialog from '@/components/app/ConversationManageDialog.vue'
import EmptyState from '@/components/app/EmptyState.vue'
import ErrorState from '@/components/app/ErrorState.vue'
import AppPagination from '@/components/app/AppPagination.vue'
import { Button, buttonVariants } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { NativeSelect, type SelectOption } from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { Card, CardContent } from '@/components/ui/card'
import { useTaskListStore, type TaskFilter } from '@/stores/taskList'
import { TASK_STATUS_OPTIONS } from '@/lib/labels'
import { formatDateTime, formatNumber } from '@/lib/format'
import type { TaskListItem, TaskStatus } from '@/types/api'

const store = useTaskListStore()
const createOpen = ref(false)
const cancelOpen = ref(false)
const cancelTarget = ref<TaskListItem | null>(null)
const cancelError = ref<string | null>(null)
const cancelBusy = ref(false)
const deleteOpen = ref(false)
const deleteTarget = ref<TaskListItem | null>(null)
const deleteError = ref<string | null>(null)
const deleteBusy = ref(false)
const conversationOpen = ref(false)
const manualRefreshing = ref(false)

const filters: { value: TaskFilter; label: string }[] = [
  { value: 'all', label: '全部' },
  ...TASK_STATUS_OPTIONS.map((option) => ({ value: option.value, label: option.label })),
]

const filterOptions = computed<SelectOption[]>(() =>
  filters.map((item) => ({ value: item.value, label: item.label })),
)

const activeStatuses: TaskStatus[] = ['pending', 'running', 'waiting_approval']

onMounted(() => store.start())
onUnmounted(() => store.stop())

async function refresh(): Promise<void> {
  manualRefreshing.value = true
  try {
    await store.fetch()
  } finally {
    manualRefreshing.value = false
  }
}

function setFilter(value: string): void {
  const candidate = filters.find((item) => item.value === value)
  if (candidate) {
    store.setFilter(candidate.value)
  }
}

function canCancel(task: TaskListItem): boolean {
  return activeStatuses.includes(task.status)
}

function canDelete(task: TaskListItem): boolean {
  return !activeStatuses.includes(task.status)
}

function askDelete(task: TaskListItem): void {
  deleteTarget.value = task
  deleteError.value = null
  deleteOpen.value = true
}

async function confirmDelete(): Promise<void> {
  const target = deleteTarget.value
  if (!target) {
    return
  }
  deleteBusy.value = true
  deleteError.value = null
  const result = await store.remove(target.id)
  deleteBusy.value = false
  if (result.ok) {
    toast.success(result.message)
    deleteOpen.value = false
    deleteTarget.value = null
  } else {
    deleteError.value = result.message
  }
}

function askCancel(task: TaskListItem): void {
  cancelTarget.value = task
  cancelError.value = null
  cancelOpen.value = true
}

async function confirmCancel(): Promise<void> {
  const target = cancelTarget.value
  if (!target) {
    return
  }
  cancelBusy.value = true
  cancelError.value = null
  const result = await store.cancel(target.id)
  cancelBusy.value = false
  if (result.ok) {
    toast.success(result.message)
    cancelOpen.value = false
    cancelTarget.value = null
  } else {
    cancelError.value = result.message
  }
}

function onCreated(): void {
  void store.fetch()
}
</script>

<template>
  <div class="space-y-6">
    <PageHeader
      eyebrow="任务队列"
      title="任务管理"
      description="按状态筛选任务、创建新任务并取消仍在进行中的执行。点击任务或“查看详情”可查看运行记录与执行步骤。"
    >
      <template #actions>
        <Button variant="outline" @click="conversationOpen = true">管理会话</Button>
        <Button variant="outline" :disabled="manualRefreshing || store.loading" @click="refresh">
          <RefreshCw
            :class="['h-4 w-4', manualRefreshing || store.loading ? 'animate-spin' : '']"
            aria-hidden="true"
          />
          刷新
        </Button>
        <Button @click="createOpen = true">
          <Plus class="h-4 w-4" aria-hidden="true" />
          新建任务
        </Button>
      </template>
    </PageHeader>

    <div class="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
      <div
        class="hidden flex-wrap items-center gap-1.5 md:flex"
        role="group"
        aria-label="按状态筛选"
      >
        <button
          v-for="item in filters"
          :key="item.value"
          type="button"
          :aria-pressed="store.filter === item.value"
          :class="[
            'rounded-full border px-3 py-1.5 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
            store.filter === item.value
              ? 'border-primary bg-primary text-primary-foreground shadow-sm'
              : 'border-border bg-card text-muted-foreground hover:bg-accent hover:text-foreground',
          ]"
          @click="store.setFilter(item.value)"
        >
          {{ item.label }}
        </button>
      </div>

      <div class="md:hidden">
        <NativeSelect
          :model-value="store.filter"
          :options="filterOptions"
          aria-label="按状态筛选"
          @update:model-value="setFilter"
        />
      </div>

      <p class="text-xs text-muted-foreground">
        共
        <span class="font-medium text-foreground tabular-nums" data-task-total>{{
          store.hasLoaded ? formatNumber(store.total) : '—'
        }}</span>
        条
        <span v-if="store.hasFilters">（已筛选）</span>
      </p>
    </div>

    <ErrorState
      v-if="store.error && store.items.length === 0"
      :description="store.error"
      @retry="refresh"
    />

    <template v-else>
      <div
        v-if="store.error"
        class="flex items-start gap-2 rounded-lg border border-warning/30 bg-warning/5 px-3 py-2 text-xs text-amber-700 dark:text-amber-300"
        role="status"
      >
        <CircleAlert class="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
        {{ store.error }}
      </div>

      <Card>
        <CardContent class="p-0">
          <!-- 桌面表格 -->
          <div v-if="store.loading && store.items.length === 0" class="space-y-3 p-5">
            <Skeleton v-for="index in 6" :key="index" class="h-14" />
          </div>

          <div v-else-if="store.isEmpty" class="p-2">
            <EmptyState
              :icon="store.hasFilters ? SearchX : ListTodo"
              :title="store.hasFilters ? '当前筛选下没有任务' : '还没有任务'"
              :description="
                store.hasFilters
                  ? '尝试切换状态筛选，或创建一个新任务。'
                  : '创建第一个任务，开始观察 Agent 的执行过程。'
              "
            >
              <template #action>
                <Button
                  v-if="store.hasFilters"
                  variant="outline"
                  size="sm"
                  @click="store.setFilter('all')"
                >
                  清除筛选
                </Button>
                <Button v-else size="sm" @click="createOpen = true">
                  <Plus class="h-4 w-4" aria-hidden="true" />
                  新建任务
                </Button>
              </template>
            </EmptyState>
          </div>

          <template v-else>
            <div class="hidden overflow-x-auto md:block">
              <table class="w-full min-w-[760px] text-left text-sm">
                <caption class="sr-only">
                  任务列表
                </caption>
                <thead>
                  <tr
                    class="border-b bg-muted/40 text-[11px] uppercase tracking-wide text-muted-foreground"
                  >
                    <th scope="col" class="px-5 py-3 font-medium">任务目标</th>
                    <th scope="col" class="px-4 py-3 font-medium">状态</th>
                    <th scope="col" class="px-4 py-3 font-medium">创建时间</th>
                    <th
                      scope="col"
                      class="px-4 py-3 font-medium"
                      title="后端 completed_at：所有终态的结束时间"
                    >
                      结束时间
                    </th>
                    <th scope="col" class="px-5 py-3 text-right font-medium">操作</th>
                  </tr>
                </thead>
                <tbody class="divide-y">
                  <tr
                    v-for="task in store.items"
                    :key="task.id"
                    class="transition-colors hover:bg-muted/30"
                  >
                    <td class="px-5 py-4">
                      <RouterLink
                        :to="{ name: 'task-detail', params: { taskId: task.id } }"
                        class="line-clamp-2 max-w-xl font-medium leading-snug hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                        :title="task.objective"
                      >
                        {{ task.objective }}
                      </RouterLink>
                      <p class="mt-1 font-mono text-[10px] text-muted-foreground">
                        #{{ task.id.slice(0, 8) }}
                      </p>
                    </td>
                    <td class="px-4 py-4">
                      <StatusBadge :status="task.status" kind="task" />
                    </td>
                    <td
                      class="whitespace-nowrap px-4 py-4 text-xs tabular-nums text-muted-foreground"
                    >
                      {{ formatDateTime(task.created_at) }}
                    </td>
                    <td
                      class="whitespace-nowrap px-4 py-4 text-xs tabular-nums text-muted-foreground"
                    >
                      {{ formatDateTime(task.completed_at) }}
                    </td>
                    <td class="px-5 py-4 text-right">
                      <div class="flex flex-wrap items-center justify-end gap-1">
                        <RouterLink
                          :to="{ name: 'task-detail', params: { taskId: task.id } }"
                          :class="buttonVariants({ variant: 'ghost', size: 'sm' })"
                        >
                          查看详情
                        </RouterLink>
                        <Button
                          v-if="canCancel(task)"
                          variant="ghost"
                          size="sm"
                          class="text-destructive hover:bg-destructive/10 hover:text-destructive"
                          :disabled="store.cancellingId === task.id"
                          @click="askCancel(task)"
                        >
                          <XCircle class="h-3.5 w-3.5" aria-hidden="true" />
                          取消
                        </Button>
                        <Button
                          v-if="canDelete(task)"
                          variant="ghost"
                          size="sm"
                          class="text-destructive hover:bg-destructive/10 hover:text-destructive"
                          :disabled="store.deletingId === task.id"
                          @click="askDelete(task)"
                        >
                          <Trash2 class="h-3.5 w-3.5" aria-hidden="true" />
                          删除
                        </Button>
                      </div>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>

            <!-- 移动端卡片 -->
            <ul class="divide-y md:hidden">
              <li v-for="task in store.items" :key="task.id" class="space-y-3 p-4">
                <div class="flex items-start justify-between gap-2">
                  <RouterLink
                    :to="{ name: 'task-detail', params: { taskId: task.id } }"
                    class="line-clamp-3 min-w-0 flex-1 text-sm font-medium leading-snug hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  >
                    {{ task.objective }}
                  </RouterLink>
                  <StatusBadge :status="task.status" kind="task" class="shrink-0" />
                </div>
                <div class="flex items-center justify-between text-[11px] text-muted-foreground">
                  <span class="font-mono">#{{ task.id.slice(0, 8) }}</span>
                  <span>{{ formatDateTime(task.created_at) }}</span>
                </div>
                <div class="flex flex-wrap items-center gap-2">
                  <RouterLink
                    :to="{ name: 'task-detail', params: { taskId: task.id } }"
                    data-mobile-action="view"
                    :class="[buttonVariants({ variant: 'default' }), 'flex-1']"
                  >
                    查看详情
                  </RouterLink>
                  <Button
                    v-if="canCancel(task)"
                    data-mobile-action="cancel"
                    variant="ghost"
                    class="text-destructive hover:bg-destructive/10 hover:text-destructive"
                    :disabled="store.cancellingId === task.id"
                    @click="askCancel(task)"
                  >
                    <XCircle class="h-3.5 w-3.5" aria-hidden="true" />
                    取消任务
                  </Button>
                  <Button
                    v-if="canDelete(task)"
                    data-mobile-action="delete"
                    variant="ghost"
                    class="text-destructive hover:bg-destructive/10 hover:text-destructive"
                    :disabled="store.deletingId === task.id"
                    @click="askDelete(task)"
                  >
                    <Trash2 class="h-3.5 w-3.5" aria-hidden="true" />
                    删除任务
                  </Button>
                </div>
              </li>
            </ul>

            <div class="px-4 pb-4 pt-2 sm:px-5">
              <AppPagination
                :page="store.page"
                :total-pages="store.totalPages"
                :total="store.total"
                :page-size="store.pageSize"
                :page-size-options="store.pageSizeOptions"
                @update:page="store.setPage"
                @update:page-size="store.setPageSize"
              />
            </div>
          </template>
        </CardContent>
      </Card>
    </template>

    <TaskCreateDialog v-model:open="createOpen" @created="onCreated" />
    <ConversationManageDialog v-model:open="conversationOpen" />

    <Dialog
      :open="cancelOpen"
      title="取消任务"
      description="取消后任务将进入已取消终态；正在执行的外部工具副作用不会被回滚。"
      size="sm"
      @update:open="cancelOpen = $event"
    >
      <div class="space-y-4">
        <div class="rounded-lg bg-muted/60 px-3 py-2">
          <p class="line-clamp-3 text-xs leading-relaxed" :title="cancelTarget?.objective">
            {{ cancelTarget?.objective }}
          </p>
        </div>
        <div
          v-if="cancelError"
          class="rounded-lg border border-destructive/25 bg-destructive/5 px-3 py-2 text-xs text-destructive"
          role="alert"
        >
          {{ cancelError }}
        </div>
        <div class="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <Button variant="ghost" :disabled="cancelBusy" @click="cancelOpen = false">返回</Button>
          <Button variant="destructive" :loading="cancelBusy" @click="confirmCancel">
            确认取消
          </Button>
        </div>
      </div>
    </Dialog>

    <Dialog
      :open="deleteOpen"
      title="删除任务"
      description="删除后任务将从列表与详情中隐藏；执行记录、工具结果与最终答案仍会保留在服务端。"
      size="sm"
      @update:open="deleteOpen = $event"
    >
      <div class="space-y-4">
        <div class="rounded-lg bg-muted/60 px-3 py-2">
          <p class="line-clamp-3 text-xs leading-relaxed" :title="deleteTarget?.objective">
            {{ deleteTarget?.objective }}
          </p>
        </div>
        <div
          v-if="deleteError"
          class="rounded-lg border border-destructive/25 bg-destructive/5 px-3 py-2 text-xs text-destructive"
          role="alert"
        >
          {{ deleteError }}
        </div>
        <div class="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <Button variant="ghost" :disabled="deleteBusy" @click="deleteOpen = false">返回</Button>
          <Button variant="destructive" :loading="deleteBusy" @click="confirmDelete">
            确认删除
          </Button>
        </div>
      </div>
    </Dialog>
  </div>
</template>
