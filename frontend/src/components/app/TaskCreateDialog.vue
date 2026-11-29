<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ShieldCheck, Sparkles } from 'lucide-vue-next'
import { toast } from 'vue-sonner'
import { Dialog } from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { taskApi } from '@/api/tasks'
import { errorMessage, isAxiosError } from '@/lib/errors'
import type { TaskCreated } from '@/types/api'

const MAX_LENGTH = 16000

const props = defineProps<{
  open: boolean
}>()

const emit = defineEmits<{
  'update:open': [value: boolean]
  created: [task: TaskCreated]
}>()

const objective = ref('')
const error = ref<string | null>(null)
const submitting = ref(false)
const idempotencyKey = ref(createKey())
const failedOnce = ref(false)

const trimmed = computed(() => objective.value.trim())
const tooLong = computed(() => objective.value.length > MAX_LENGTH)
const canSubmit = computed(() => trimmed.value.length > 0 && !tooLong.value && !submitting.value)

function createKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `tf-${Date.now()}-${Math.random().toString(36).slice(2)}`
}

function reset(): void {
  objective.value = ''
  error.value = null
  submitting.value = false
  failedOnce.value = false
  idempotencyKey.value = createKey()
}

watch(
  () => props.open,
  (open) => {
    if (open) {
      reset()
    }
  },
)

watch(objective, () => {
  if (failedOnce.value && !submitting.value) {
    idempotencyKey.value = createKey()
    failedOnce.value = false
  }
})

function setOpen(value: boolean): void {
  if (!value && submitting.value) {
    return
  }
  emit('update:open', value)
}

async function submit(): Promise<void> {
  if (!canSubmit.value) {
    error.value = tooLong.value ? `任务目标不能超过 ${MAX_LENGTH} 个字符。` : '请输入任务目标。'
    return
  }
  error.value = null
  submitting.value = true
  try {
    const task = await taskApi.create({ objective: trimmed.value }, idempotencyKey.value)
    toast.success('任务已创建并进入队列。')
    emit('created', task)
    emit('update:open', false)
    reset()
  } catch (cause) {
    failedOnce.value = true
    if (isAxiosError(cause) && cause.response?.data?.code === 40904) {
      idempotencyKey.value = createKey()
    }
    error.value = errorMessage(cause, '创建任务失败，请稍后重试。')
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <Dialog
    :open="open"
    title="新建任务"
    description="提交后系统会创建任务与初始执行记录，并由运行中的 Agent 调度器接管。"
    @update:open="setOpen"
  >
    <form class="space-y-4" @submit.prevent="submit">
      <div class="space-y-2">
        <label for="task-objective" class="text-sm font-medium">任务目标</label>
        <Textarea
          id="task-objective"
          v-model="objective"
          class="min-h-32 resize-y"
          placeholder="例如：整理本周 AI 行业动态，输出一份带来源链接的中文摘要。"
          :aria-invalid="Boolean(error)"
          aria-describedby="task-objective-help"
        />
        <div id="task-objective-help" class="flex items-center justify-between text-[11px]">
          <span class="text-muted-foreground">请描述目标、约束与期望输出。</span>
          <span :class="tooLong ? 'font-medium text-destructive' : 'text-muted-foreground'">
            {{ objective.length.toLocaleString('zh-CN') }} /
            {{ MAX_LENGTH.toLocaleString('zh-CN') }}
          </span>
        </div>
      </div>

      <div
        v-if="error"
        class="rounded-lg border border-destructive/25 bg-destructive/5 px-3 py-2 text-xs text-destructive"
        role="alert"
      >
        {{ error }}
      </div>

      <div
        class="flex items-center gap-2 rounded-lg bg-muted/60 px-3 py-2 text-[11px] text-muted-foreground"
      >
        <ShieldCheck
          class="h-3.5 w-3.5 shrink-0 text-success dark:text-emerald-300"
          aria-hidden="true"
        />
        已启用 Idempotency-Key；网络重试不会重复创建任务。
      </div>

      <div class="flex flex-col-reverse gap-2 pt-1 sm:flex-row sm:justify-end">
        <Button variant="ghost" :disabled="submitting" @click="setOpen(false)">取消</Button>
        <Button type="submit" :loading="submitting" :disabled="!canSubmit">
          <Sparkles class="h-4 w-4" aria-hidden="true" />
          创建任务
        </Button>
      </div>
    </form>
  </Dialog>
</template>
