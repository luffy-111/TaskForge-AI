<script setup lang="ts">
import { ref, watch } from 'vue'
import { RefreshCw, Trash2 } from 'lucide-vue-next'
import { toast } from 'vue-sonner'
import { Dialog } from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { conversationApi } from '@/api/conversations'
import { errorMessage } from '@/lib/errors'
import { formatDateTime } from '@/lib/format'
import type { ConversationListItem } from '@/types/api'

const props = defineProps<{
  open: boolean
}>()

const emit = defineEmits<{
  'update:open': [value: boolean]
}>()

const items = ref<ConversationListItem[]>([])
const loading = ref(false)
const error = ref<string | null>(null)
const deletingId = ref<string | null>(null)
const target = ref<ConversationListItem | null>(null)

function setOpen(value: boolean): void {
  if (!value && deletingId.value !== null) {
    return
  }
  emit('update:open', value)
}

async function load(): Promise<void> {
  loading.value = true
  error.value = null
  try {
    const page = await conversationApi.list(1, 100)
    items.value = page.items
  } catch (cause) {
    error.value = errorMessage(cause, '会话列表加载失败，请稍后重试。')
  } finally {
    loading.value = false
  }
}

function askDelete(conversation: ConversationListItem): void {
  if (deletingId.value !== null) {
    return
  }
  target.value = conversation
}

async function confirmDelete(): Promise<void> {
  const conversation = target.value
  if (!conversation || deletingId.value !== null) {
    return
  }
  deletingId.value = conversation.id
  try {
    await conversationApi.delete(conversation.id)
    target.value = null
    toast.success('会话已删除；关联历史任务仍可通过任务列表独立访问。')
    await load()
  } catch (cause) {
    // Do not remove the row on an unconfirmed failure; reload authority.
    toast.error(errorMessage(cause, '删除会话失败，请刷新后重试。'))
    await load()
  } finally {
    deletingId.value = null
  }
}

watch(
  () => props.open,
  (open) => {
    if (open) {
      target.value = null
      void load()
    }
  },
  { immediate: true },
)
</script>

<template>
  <Dialog
    :open="open"
    title="管理会话"
    description="删除会话后，该会话及消息不再显示；包含进行中任务的会话必须先等待任务结束。"
    size="lg"
    @update:open="setOpen"
  >
    <div class="space-y-4">
      <div class="flex items-center justify-between gap-2">
        <p class="text-xs text-muted-foreground">仅显示当前账户最近 100 个会话。</p>
        <Button variant="outline" size="sm" :disabled="loading" @click="load">
          <RefreshCw class="h-3.5 w-3.5" :class="{ 'animate-spin': loading }" aria-hidden="true" />
          刷新
        </Button>
      </div>

      <div
        v-if="error"
        class="rounded-lg border border-destructive/25 bg-destructive/5 px-3 py-2 text-xs text-destructive"
        role="alert"
      >
        {{ error }}
      </div>

      <ul v-if="items.length > 0" class="max-h-80 divide-y overflow-y-auto rounded-lg border">
        <li
          v-for="conversation in items"
          :key="conversation.id"
          class="flex flex-col gap-2 p-3 sm:flex-row sm:items-center sm:justify-between"
        >
          <div class="min-w-0">
            <p class="truncate text-sm font-medium">{{ conversation.title }}</p>
            <p class="text-[11px] text-muted-foreground">
              {{ conversation.message_count }} 条消息 · 更新于
              {{ formatDateTime(conversation.updated_at) }}
            </p>
          </div>
          <Button
            variant="ghost"
            size="sm"
            class="shrink-0 self-start text-destructive hover:bg-destructive/10 hover:text-destructive"
            :disabled="deletingId !== null"
            @click="askDelete(conversation)"
          >
            <Trash2 class="h-3.5 w-3.5" aria-hidden="true" />
            删除
          </Button>
        </li>
      </ul>
      <p
        v-else-if="!loading"
        class="rounded-lg bg-muted/40 px-3 py-6 text-center text-xs text-muted-foreground"
      >
        暂无可显示的会话。
      </p>

      <Dialog
        :open="target !== null"
        title="删除会话"
        description="删除后会话与消息不再显示；历史任务、执行记录与工具结果不会因此删除。"
        size="sm"
        @update:open="
          (value: boolean) => {
            if (!value) target = null
          }
        "
      >
        <div class="space-y-4">
          <p class="line-clamp-3 text-xs">{{ target?.title }}</p>
          <div class="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
            <Button variant="ghost" :disabled="deletingId !== null" @click="target = null">
              返回
            </Button>
            <Button variant="destructive" :loading="deletingId !== null" @click="confirmDelete">
              确认删除
            </Button>
          </div>
        </div>
      </Dialog>
    </div>
  </Dialog>
</template>
