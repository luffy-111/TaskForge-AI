<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { ArrowRight, ChevronLeft, ChevronRight, ShieldCheck } from 'lucide-vue-next'
import { toast } from 'vue-sonner'
import PageHeader from '@/components/app/PageHeader.vue'
import EmptyState from '@/components/app/EmptyState.vue'
import ErrorState from '@/components/app/ErrorState.vue'
import StatusBadge from '@/components/app/StatusBadge.vue'
import JsonViewer from '@/components/app/JsonViewer.vue'
import ApprovalDecisionDialog from '@/components/app/ApprovalDecisionDialog.vue'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Dialog } from '@/components/ui/dialog'
import { Skeleton } from '@/components/ui/skeleton'
import { useApprovalStore } from '@/stores/approvals'
import { APPROVAL_STATUS_LABELS, RISK_LEVEL_LABELS } from '@/lib/labels'
import { formatDateTime } from '@/lib/format'
import type { ApprovalStatus } from '@/types/api'

const store = useApprovalStore()

const STATUS_TABS: readonly { value: ApprovalStatus; label: string }[] = [
  { value: 'pending', label: APPROVAL_STATUS_LABELS.pending },
  { value: 'approved', label: APPROVAL_STATUS_LABELS.approved },
  { value: 'rejected', label: APPROVAL_STATUS_LABELS.rejected },
  { value: 'expired', label: APPROVAL_STATUS_LABELS.expired },
]

const detailOpen = ref(false)
const decisionOpen = ref(false)
const decision = ref<'approve' | 'reject' | null>(null)
const dialogError = ref<string | null>(null)

const detail = computed(() => store.detail)
const detailPending = computed(() => detail.value?.status === 'pending')
const toolName = computed(() => {
  const value = detail.value?.request_data?.tool_name
  return typeof value === 'string' && value ? value : null
})

async function openDetail(id: string): Promise<void> {
  detailOpen.value = true
  await store.loadDetail(id)
}

function closeDetail(): void {
  detailOpen.value = false
  store.clearDetail()
}

function askDecision(next: 'approve' | 'reject'): void {
  decision.value = next
  dialogError.value = null
  decisionOpen.value = true
}

async function confirmDecision(reason: string): Promise<void> {
  if (!detail.value || !decision.value) {
    return
  }
  const outcome = await store.decide(detail.value.id, decision.value, reason)
  if (outcome.ok) {
    toast.success(outcome.message)
    decisionOpen.value = false
    return
  }
  dialogError.value = outcome.message
  if (outcome.conflict) {
    decisionOpen.value = false
    toast.info(outcome.message)
  }
}

function taskLink(taskId: string): string {
  return `/tasks/${taskId}`
}

onMounted(() => {
  void store.loadList(store.listStatus, 1)
})
</script>

<template>
  <div class="space-y-6" data-approvals-page>
    <PageHeader
      eyebrow="人工审批"
      title="人工审批"
      description="查看并处理 Agent 请求的工具授权。批准与拒绝均需人工确认，不会自动提交。"
    />

    <Card>
      <CardHeader class="space-y-3 border-b bg-muted/30">
        <div class="flex flex-wrap items-center justify-between gap-3">
          <CardTitle class="flex items-center gap-2 text-sm">
            <ShieldCheck class="h-4 w-4 text-primary" aria-hidden="true" />
            审批记录
          </CardTitle>
          <span class="text-xs text-muted-foreground">
            共
            <span class="font-medium tabular-nums text-foreground">{{ store.listTotal }}</span> 条
          </span>
        </div>
        <div class="flex flex-wrap gap-1.5" role="tablist" aria-label="审批状态筛选">
          <button
            v-for="tab in STATUS_TABS"
            :key="tab.value"
            type="button"
            role="tab"
            :aria-selected="store.listStatus === tab.value"
            :class="[
              'rounded-full border px-3 py-1 text-[11px] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
              store.listStatus === tab.value
                ? 'border-primary/40 bg-primary/10 font-medium text-primary'
                : 'border-border text-muted-foreground hover:bg-muted/50',
            ]"
            @click="store.selectListStatus(tab.value)"
          >
            {{ tab.label }}
          </button>
        </div>
      </CardHeader>

      <CardContent class="space-y-3 pt-4">
        <div v-if="store.listLoading" class="space-y-2" aria-busy="true">
          <Skeleton v-for="index in 4" :key="index" class="h-20" />
        </div>

        <ErrorState
          v-else-if="store.listError"
          :description="store.listError"
          @retry="store.loadList(store.listStatus, store.listPage)"
        />

        <EmptyState
          v-else-if="store.listIsEmpty"
          :icon="ShieldCheck"
          :title="`暂无${APPROVAL_STATUS_LABELS[store.listStatus]}记录`"
          description="审批记录仅来自后端真实接口；不会用演示数据填充。"
        />

        <template v-else>
          <ul class="divide-y">
            <li v-for="item in store.listItems" :key="item.id">
              <button
                type="button"
                class="flex w-full flex-wrap items-center gap-3 px-1 py-3 text-left transition-colors hover:bg-muted/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
                :data-approval-id="item.id"
                :data-approval-status="item.status"
                @click="openDetail(item.id)"
              >
                <div class="min-w-0 flex-1 space-y-1">
                  <div class="flex flex-wrap items-center gap-2">
                    <span class="text-sm font-medium">{{ item.title }}</span>
                    <StatusBadge :status="item.status" kind="approval" />
                    <Badge variant="outline">{{ RISK_LEVEL_LABELS[item.risk_level] }}</Badge>
                  </div>
                  <p class="text-[11px] text-muted-foreground">
                    任务
                    <RouterLink
                      :to="taskLink(item.task_id)"
                      class="font-mono text-primary hover:underline"
                      @click.stop
                    >
                      #{{ item.task_id.slice(0, 8) }}
                    </RouterLink>
                    <span class="mx-1.5">·</span>
                    请求 {{ formatDateTime(item.created_at) }}
                    <span class="mx-1.5">·</span>
                    到期 {{ formatDateTime(item.expires_at) }}
                  </p>
                </div>
                <ArrowRight class="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
              </button>
            </li>
          </ul>

          <div class="flex flex-wrap items-center justify-between gap-2">
            <p class="text-[11px] text-muted-foreground">
              第 {{ store.listPage }} / {{ Math.max(store.listTotalPages, 1) }} 页 · 每页
              {{ store.listPageSize }} 条
            </p>
            <div class="flex gap-2">
              <Button
                variant="outline"
                size="sm"
                :disabled="store.listPage <= 1 || store.listLoading"
                @click="store.loadList(store.listStatus, store.listPage - 1)"
              >
                <ChevronLeft class="h-3.5 w-3.5" aria-hidden="true" />
                上一页
              </Button>
              <Button
                variant="outline"
                size="sm"
                :disabled="!store.listHasMore || store.listLoading"
                @click="store.nextListPage()"
              >
                下一页
                <ChevronRight class="h-3.5 w-3.5" aria-hidden="true" />
              </Button>
            </div>
          </div>
        </template>
      </CardContent>
    </Card>

    <Dialog
      :open="detailOpen"
      title="审批详情"
      description="审批只关联任务；公开接口不提供 Run 级关联，本页不猜测所属 Run。"
      size="lg"
      data-approval-detail-dialog
      @update:open="(open) => (open ? (detailOpen = true) : closeDetail())"
    >
      <div v-if="store.detailLoading" class="space-y-2" aria-busy="true">
        <Skeleton class="h-6 w-1/2" />
        <Skeleton class="h-24" />
      </div>
      <div
        v-else-if="store.detailError"
        class="rounded-lg border border-destructive/25 bg-destructive/5 px-3 py-2 text-xs text-destructive"
        role="alert"
      >
        {{ store.detailError }}
      </div>
      <div v-else-if="detail" class="space-y-4">
        <div class="flex flex-wrap items-center gap-2">
          <span class="text-sm font-medium">{{ detail.title }}</span>
          <StatusBadge :status="detail.status" kind="approval" />
          <Badge variant="outline">{{ RISK_LEVEL_LABELS[detail.risk_level] }}</Badge>
        </div>
        <p v-if="toolName" class="font-mono text-[11px] text-muted-foreground">
          工具 {{ toolName }}
        </p>
        <p v-if="detail.description" class="text-xs leading-relaxed text-muted-foreground">
          {{ detail.description }}
        </p>
        <dl class="grid gap-2 text-[11px] sm:grid-cols-2">
          <div class="rounded-lg bg-muted/40 px-3 py-2">
            <dt class="text-muted-foreground">所属任务</dt>
            <dd class="mt-0.5">
              <RouterLink
                :to="taskLink(detail.task_id)"
                class="font-mono text-primary hover:underline"
              >
                {{ detail.task_id }}
              </RouterLink>
            </dd>
          </div>
          <div class="rounded-lg bg-muted/40 px-3 py-2">
            <dt class="text-muted-foreground">请求时间</dt>
            <dd class="mt-0.5 tabular-nums">{{ formatDateTime(detail.created_at) }}</dd>
          </div>
          <div class="rounded-lg bg-muted/40 px-3 py-2">
            <dt class="text-muted-foreground">到期时间</dt>
            <dd class="mt-0.5 tabular-nums">{{ formatDateTime(detail.expires_at) }}</dd>
          </div>
          <div class="rounded-lg bg-muted/40 px-3 py-2">
            <dt class="text-muted-foreground">决策时间</dt>
            <dd class="mt-0.5 tabular-nums">{{ formatDateTime(detail.decided_at) }}</dd>
          </div>
        </dl>
        <p v-if="detail.decision_reason" class="text-xs text-muted-foreground">
          决策备注：{{ detail.decision_reason }}
        </p>
        <JsonViewer
          :value="detail.request_data"
          label="公开请求内容"
          empty-text="后端未公开可展示的请求字段。"
        />

        <div v-if="detailPending" class="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <Button variant="ghost" @click="closeDetail">关闭</Button>
          <Button
            variant="destructive"
            :disabled="store.decidingId !== null"
            @click="askDecision('reject')"
          >
            拒绝
          </Button>
          <Button :disabled="store.decidingId !== null" @click="askDecision('approve')">
            批准
          </Button>
        </div>
        <div v-else class="flex justify-end">
          <Button variant="outline" @click="closeDetail">关闭</Button>
        </div>
      </div>
    </Dialog>

    <ApprovalDecisionDialog
      v-model:open="decisionOpen"
      :decision="decision"
      :approval="detail"
      :submitting="store.decidingId !== null"
      :error="dialogError"
      @confirm="confirmDecision"
    />
  </div>
</template>
