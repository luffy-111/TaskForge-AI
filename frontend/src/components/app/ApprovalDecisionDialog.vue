<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ShieldAlert } from 'lucide-vue-next'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { Textarea } from '@/components/ui/textarea'
import JsonViewer from '@/components/app/JsonViewer.vue'
import StatusBadge from '@/components/app/StatusBadge.vue'
import { RISK_LEVEL_LABELS } from '@/lib/labels'
import type { ApprovalDetail } from '@/types/api'

const props = defineProps<{
  open: boolean
  decision: 'approve' | 'reject' | null
  approval: ApprovalDetail | null
  submitting: boolean
  error: string | null
}>()

const emit = defineEmits<{
  'update:open': [value: boolean]
  confirm: [reason: string]
}>()

const reason = ref('')

watch(
  () => props.open,
  (open) => {
    if (open) {
      reason.value = ''
    }
  },
)

const toolName = computed(() => {
  const value = props.approval?.request_data?.tool_name
  return typeof value === 'string' && value ? value : null
})

const isPending = computed(() => props.approval?.status === 'pending')
const canSubmit = computed(() => isPending.value && !props.submitting)

const title = computed(() =>
  props.decision === 'reject' ? '确认拒绝该工具调用？' : '确认批准该工具调用？',
)

const description = computed(() =>
  props.decision === 'reject'
    ? '拒绝后 Runtime 将按真实审批状态恢复或终止；任务终态以权威数据为准。'
    : '批准只代表授权成功，不代表工具已经执行；Agent 恢复后的结果以真实执行记录为准。',
)

function close(): void {
  if (!props.submitting) {
    emit('update:open', false)
  }
}

function onOpenChange(value: boolean): void {
  // 提交进行中禁止关闭，避免用户误以为请求被取消；请求结果仍以权威状态为准。
  if (value || !props.submitting) {
    emit('update:open', value)
  }
}

function confirm(): void {
  if (canSubmit.value) {
    emit('confirm', reason.value)
  }
}
</script>

<template>
  <Dialog
    :open="open"
    :title="title"
    :description="description"
    size="default"
    data-approval-decision-dialog
    @update:open="onOpenChange"
  >
    <div v-if="approval" class="space-y-3">
      <div class="rounded-lg border bg-muted/20 px-3 py-2.5">
        <div class="flex flex-wrap items-center gap-2">
          <ShieldAlert class="h-4 w-4 text-warning" aria-hidden="true" />
          <span class="text-sm font-medium">{{ approval.title }}</span>
          <StatusBadge :status="approval.status" kind="approval" />
          <Badge variant="outline">{{ RISK_LEVEL_LABELS[approval.risk_level] }}</Badge>
        </div>
        <p v-if="toolName" class="mt-1 font-mono text-[11px] text-muted-foreground">
          工具 {{ toolName }}
        </p>
        <p
          v-if="approval.description"
          class="mt-1 text-[11px] leading-relaxed text-muted-foreground"
        >
          {{ approval.description }}
        </p>
      </div>

      <JsonViewer
        :value="approval.request_data"
        label="公开请求内容"
        empty-text="后端未公开可展示的请求字段。"
      />

      <div class="space-y-1">
        <label for="approval-reason" class="text-xs font-medium">决策备注（可选）</label>
        <Textarea
          id="approval-reason"
          v-model="reason"
          maxlength="2000"
          placeholder="可记录批准或拒绝的原因"
          :disabled="submitting"
        />
        <p class="text-right text-[10px] text-muted-foreground">{{ reason.length }} / 2000</p>
      </div>

      <p
        v-if="error"
        class="rounded-lg border border-destructive/25 bg-destructive/5 px-3 py-2 text-xs text-destructive"
        role="alert"
      >
        {{ error }}
      </p>

      <p
        v-if="!isPending"
        class="rounded-lg border border-warning/30 bg-warning/5 px-3 py-2 text-xs text-amber-700 dark:text-amber-300"
        role="status"
        data-approval-not-pending
      >
        该审批已处理或已过期，不能再次提交；状态已按服务端权威数据刷新。
      </p>

      <div class="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button variant="ghost" :disabled="submitting" @click="close">
          {{ isPending ? '取消' : '关闭' }}
        </Button>
        <Button
          v-if="isPending"
          :variant="decision === 'reject' ? 'destructive' : 'default'"
          :loading="submitting"
          :disabled="!canSubmit"
          @click="confirm"
        >
          {{ decision === 'reject' ? '确认拒绝' : '确认批准' }}
        </Button>
      </div>
    </div>
  </Dialog>
</template>
