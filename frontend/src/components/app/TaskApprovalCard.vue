<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { ArrowRight, ShieldAlert, ShieldCheck } from 'lucide-vue-next'
import { toast } from 'vue-sonner'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button, buttonVariants } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import StatusBadge from '@/components/app/StatusBadge.vue'
import JsonViewer from '@/components/app/JsonViewer.vue'
import ApprovalDecisionDialog from '@/components/app/ApprovalDecisionDialog.vue'
import { useApprovalStore } from '@/stores/approvals'
import { RISK_LEVEL_LABELS } from '@/lib/labels'
import { formatDateTime } from '@/lib/format'

const props = defineProps<{
  taskId: string
  approvalId?: string | null
}>()

const emit = defineEmits<{
  decided: []
}>()

const store = useApprovalStore()
const dialogOpen = ref(false)
const decision = ref<'approve' | 'reject' | null>(null)
const dialogError = ref<string | null>(null)

const approval = computed(() => store.taskApproval)
const toolName = computed(() => {
  const value = approval.value?.request_data?.tool_name
  return typeof value === 'string' && value ? value : null
})
const pending = computed(() => approval.value?.status === 'pending')

async function load(): Promise<void> {
  await store.loadTaskApproval(props.taskId, props.approvalId ?? null)
}

function openDecision(next: 'approve' | 'reject'): void {
  decision.value = next
  dialogError.value = null
  dialogOpen.value = true
}

async function confirm(reason: string): Promise<void> {
  if (!approval.value || !decision.value) {
    return
  }
  const outcome = await store.decide(approval.value.id, decision.value, reason)
  if (outcome.ok) {
    toast.success(outcome.message)
    dialogOpen.value = false
    emit('decided')
    return
  }
  dialogError.value = outcome.message
  if (outcome.conflict) {
    // 冲突时权威状态已刷新：关闭旧决策对话框，避免用户在过期状态上重复提交。
    dialogOpen.value = false
    toast.info(outcome.message)
    emit('decided')
  }
}

watch(
  () => [props.taskId, props.approvalId] as const,
  () => {
    void load()
  },
  { immediate: true },
)
</script>

<template>
  <Card data-task-approval>
    <CardHeader class="flex flex-row items-center justify-between space-y-0 border-b bg-muted/30">
      <CardTitle class="flex items-center gap-2 text-sm">
        <ShieldAlert class="h-4 w-4 text-warning" aria-hidden="true" />
        等待人工审批
      </CardTitle>
      <RouterLink
        to="/approvals"
        class="inline-flex items-center gap-1 text-[11px] text-primary hover:underline"
      >
        审批中心
        <ArrowRight class="h-3 w-3" aria-hidden="true" />
      </RouterLink>
    </CardHeader>
    <CardContent class="space-y-3 pt-4">
      <div v-if="store.taskApprovalLoading" class="space-y-2" aria-busy="true">
        <Skeleton class="h-5 w-2/3" />
        <Skeleton class="h-20" />
      </div>

      <template v-else-if="approval">
        <div class="flex flex-wrap items-center gap-2">
          <span class="text-sm font-medium">{{ approval.title }}</span>
          <StatusBadge :status="approval.status" kind="approval" />
          <Badge variant="outline">{{ RISK_LEVEL_LABELS[approval.risk_level] }}</Badge>
        </div>
        <p v-if="toolName" class="font-mono text-[11px] text-muted-foreground">
          工具 {{ toolName }}
        </p>
        <p v-if="approval.description" class="text-[11px] leading-relaxed text-muted-foreground">
          {{ approval.description }}
        </p>
        <dl class="grid gap-2 text-[11px] sm:grid-cols-2">
          <div class="rounded-lg bg-muted/40 px-3 py-2">
            <dt class="text-muted-foreground">请求时间</dt>
            <dd class="mt-0.5 font-medium tabular-nums">
              {{ formatDateTime(approval.created_at) }}
            </dd>
          </div>
          <div class="rounded-lg bg-muted/40 px-3 py-2">
            <dt class="text-muted-foreground">到期时间</dt>
            <dd class="mt-0.5 font-medium tabular-nums">
              {{ formatDateTime(approval.expires_at) }}
            </dd>
          </div>
        </dl>
        <JsonViewer
          :value="approval.request_data"
          label="公开请求内容"
          empty-text="后端未公开可展示的请求字段。"
        />
        <div v-if="pending" class="flex flex-wrap gap-2">
          <Button
            variant="default"
            size="sm"
            :disabled="store.decidingId !== null"
            @click="openDecision('approve')"
          >
            <ShieldCheck class="h-3.5 w-3.5" aria-hidden="true" />
            批准
          </Button>
          <Button
            variant="destructive"
            size="sm"
            :disabled="store.decidingId !== null"
            @click="openDecision('reject')"
          >
            拒绝
          </Button>
        </div>
        <p v-else class="text-[11px] leading-relaxed text-muted-foreground">
          该审批已处理；Agent 恢复后的执行记录会通过实时连接与权威接口更新。
        </p>
        <p v-if="approval.decision_reason" class="text-[11px] text-muted-foreground">
          决策备注：{{ approval.decision_reason }}
        </p>
      </template>

      <template v-else>
        <p class="text-[11px] leading-relaxed text-muted-foreground">
          Agent 已暂停并等待人工授权。公开审批列表不支持按任务过滤；本页只展示能够通过
          <code class="font-mono">task_id</code> 可靠关联的审批记录，不猜测归属。
        </p>
        <p
          v-if="store.taskApprovalError"
          class="rounded-lg border border-warning/30 bg-warning/5 px-3 py-2 text-[11px] text-amber-700 dark:text-amber-300"
          role="status"
        >
          {{ store.taskApprovalError }}
        </p>
        <div class="flex flex-wrap gap-2">
          <RouterLink to="/approvals" :class="buttonVariants({ variant: 'default', size: 'sm' })">
            前往审批中心
          </RouterLink>
          <Button variant="outline" size="sm" @click="load">重新检查</Button>
        </div>
      </template>
    </CardContent>

    <ApprovalDecisionDialog
      v-model:open="dialogOpen"
      :decision="decision"
      :approval="approval"
      :submitting="store.decidingId !== null"
      :error="dialogError"
      @confirm="confirm"
    />
  </Card>
</template>
