<script setup lang="ts">
import { computed, ref } from 'vue'
import { Check, CheckCircle2, ChevronDown, Copy, XCircle } from 'lucide-vue-next'
import { toast } from 'vue-sonner'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import StatusBadge from '@/components/app/StatusBadge.vue'
import JsonViewer from '@/components/app/JsonViewer.vue'
import {
  passedCheckCount,
  verificationStatusLabel,
  verificationTone,
  type StructuredFinalAnswer,
  type StructuredStep,
  type StructuredToolResult,
} from '@/lib/finalAnswer'

const props = defineProps<{
  answer: StructuredFinalAnswer
  raw: string
}>()

const copied = ref(false)

const summary = computed(() => props.answer.verification.summary)
const answerBasis = computed(() => props.answer.verification.answerBasis)
const checks = computed(() => props.answer.verification.checks)
const passed = computed(() => passedCheckCount(checks.value))
const tone = computed(() => verificationTone(props.answer.verification.status))
const statusLabel = computed(() => verificationStatusLabel(props.answer.verification.status))
const pretty = computed(() => {
  try {
    return JSON.stringify(JSON.parse(props.raw), null, 2)
  } catch {
    return props.raw
  }
})

function primitiveEntries(value: unknown): [string, string][] | null {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) {
    return null
  }
  const record = value as Record<string, unknown>
  const source =
    record.data !== null && typeof record.data === 'object' && !Array.isArray(record.data)
      ? (record.data as Record<string, unknown>)
      : record
  const entries: [string, string][] = []
  for (const [key, item] of Object.entries(source)) {
    if (item === null) {
      entries.push([key, 'null'])
    } else if (typeof item === 'string' || typeof item === 'number' || typeof item === 'boolean') {
      entries.push([key, String(item)])
    }
  }
  return entries.length > 0 ? entries : null
}

function stepEntries(step: StructuredStep): [string, string][] {
  return primitiveEntries(step.output) ?? []
}

function resultEntries(result: StructuredToolResult): [string, string][] {
  return primitiveEntries(result.data) ?? []
}

async function copyRaw(): Promise<void> {
  try {
    await navigator.clipboard.writeText(props.raw)
    copied.value = true
    toast.success('已复制原始完整回答。')
    window.setTimeout(() => {
      copied.value = false
    }, 1500)
  } catch {
    toast.error('复制失败，请手动选择文本复制。')
  }
}
</script>

<template>
  <div class="space-y-5">
    <section class="space-y-2" data-final-answer-result>
      <h3 class="text-xs font-semibold uppercase tracking-[0.08em] text-muted-foreground">
        任务结果
      </h3>
      <ul v-if="answerBasis.length" class="space-y-1.5">
        <li
          v-for="(item, index) in answerBasis"
          :key="`basis-${index}`"
          class="flex items-start gap-2 text-sm leading-relaxed"
        >
          <CheckCircle2 class="mt-0.5 h-3.5 w-3.5 shrink-0 text-success" aria-hidden="true" />
          <span>{{ item }}</span>
        </li>
      </ul>
      <p v-else-if="summary" class="text-sm leading-relaxed">{{ summary }}</p>
      <p v-else class="text-xs text-muted-foreground">后端未在最终回答中提供可读结果字段。</p>

      <div v-if="answer.completedSteps.length" class="space-y-2 pt-1">
        <article
          v-for="(step, index) in answer.completedSteps"
          :key="step.id ?? `step-${index}`"
          class="rounded-lg border bg-muted/10 px-3 py-2.5"
        >
          <div class="flex flex-wrap items-center gap-2">
            <span class="text-xs font-medium">{{ step.name ?? '未命名步骤' }}</span>
            <StatusBadge v-if="step.status" :status="step.status" kind="step" />
            <Badge v-if="step.toolName" variant="outline" class="font-mono">
              {{ step.toolName }}
            </Badge>
          </div>
          <dl
            v-if="stepEntries(step).length"
            class="mt-2 grid gap-1 text-[11px] sm:grid-cols-2"
            data-final-answer-output
          >
            <div
              v-for="[key, value] in stepEntries(step)"
              :key="key"
              class="flex items-baseline justify-between gap-3 rounded bg-background/70 px-2 py-1"
            >
              <dt class="shrink-0 font-mono text-muted-foreground">{{ key }}</dt>
              <dd class="break-all text-right font-medium">{{ value }}</dd>
            </div>
          </dl>
          <div v-else-if="step.output !== null" class="mt-2">
            <JsonViewer :value="step.output" label="步骤输出" />
          </div>
        </article>
      </div>
    </section>

    <section class="space-y-2" data-final-answer-verification>
      <div class="flex flex-wrap items-center gap-2">
        <h3 class="text-xs font-semibold uppercase tracking-[0.08em] text-muted-foreground">
          验证摘要
        </h3>
        <Badge :variant="tone">{{ statusLabel }}</Badge>
        <span v-if="checks.length" class="text-[11px] text-muted-foreground">
          {{ passed }} / {{ checks.length }} 项检查通过
        </span>
      </div>

      <p v-if="summary && answerBasis.length" class="text-xs leading-relaxed text-muted-foreground">
        {{ summary }}
      </p>

      <div v-if="answer.verification.unmetCriteria.length" class="space-y-1">
        <p class="text-[11px] font-medium text-destructive">未满足的验收条件</p>
        <ul class="list-disc space-y-0.5 pl-5 text-[11px] text-destructive">
          <li v-for="(item, index) in answer.verification.unmetCriteria" :key="`unmet-${index}`">
            {{ item }}
          </li>
        </ul>
      </div>

      <details v-if="checks.length" class="group rounded-lg border bg-muted/10 px-3 py-2">
        <summary
          class="flex cursor-pointer list-none items-center justify-between gap-2 text-[11px] font-medium"
        >
          查看验证项
          <ChevronDown
            class="h-3.5 w-3.5 text-muted-foreground transition-transform group-open:rotate-180"
            aria-hidden="true"
          />
        </summary>
        <ul class="mt-2 space-y-1">
          <li
            v-for="check in checks"
            :key="check.code"
            class="flex items-start gap-1.5 text-[11px] leading-relaxed"
          >
            <CheckCircle2
              v-if="check.passed"
              class="mt-0.5 h-3 w-3 shrink-0 text-success"
              aria-hidden="true"
            />
            <XCircle v-else class="mt-0.5 h-3 w-3 shrink-0 text-destructive" aria-hidden="true" />
            <span class="min-w-0">
              <span class="font-mono text-muted-foreground">{{ check.code }}</span>
              <span v-if="check.message" class="ml-1">{{ check.message }}</span>
            </span>
          </li>
        </ul>
      </details>

      <div v-if="answer.acceptanceCriteria.length" class="space-y-1">
        <p class="text-[11px] font-medium text-muted-foreground">验收条件</p>
        <ul class="list-disc space-y-0.5 pl-5 text-[11px] text-muted-foreground">
          <li v-for="(item, index) in answer.acceptanceCriteria" :key="`criteria-${index}`">
            {{ item }}
          </li>
        </ul>
      </div>

      <p v-if="answer.verification.note" class="text-[10px] leading-relaxed text-muted-foreground">
        {{ answer.verification.note }}
      </p>
    </section>

    <section v-if="answer.toolResults.length" class="space-y-2">
      <h3 class="text-xs font-semibold uppercase tracking-[0.08em] text-muted-foreground">
        工具结果
      </h3>
      <article
        v-for="(result, index) in answer.toolResults"
        :key="`tool-${index}`"
        class="rounded-lg border bg-muted/10 px-3 py-2.5"
      >
        <div class="flex flex-wrap items-center gap-2">
          <Badge v-if="result.toolName" variant="outline" class="font-mono">
            {{ result.toolName }}
          </Badge>
          <Badge
            v-if="result.outcome"
            :variant="
              result.outcome === 'succeeded'
                ? 'success'
                : result.outcome === 'failed'
                  ? 'destructive'
                  : 'warning'
            "
          >
            {{ result.outcome }}
          </Badge>
          <span v-if="result.attemptNumber !== null" class="text-[10px] text-muted-foreground">
            第 {{ result.attemptNumber }} 次尝试
          </span>
        </div>
        <dl
          v-if="resultEntries(result).length"
          class="mt-2 grid gap-1 text-[11px] sm:grid-cols-2"
          data-final-answer-output
        >
          <div
            v-for="[key, value] in resultEntries(result)"
            :key="key"
            class="flex items-baseline justify-between gap-3 rounded bg-background/70 px-2 py-1"
          >
            <dt class="shrink-0 font-mono text-muted-foreground">{{ key }}</dt>
            <dd class="break-all text-right font-medium">{{ value }}</dd>
          </div>
        </dl>
        <div v-else-if="result.data !== null" class="mt-2">
          <JsonViewer :value="result.data" label="结果输出" />
        </div>
      </article>
    </section>

    <details class="group rounded-lg border bg-muted/10 px-3 py-2" data-final-answer-structured>
      <summary
        class="flex cursor-pointer list-none items-center justify-between gap-2 text-[11px] font-medium"
      >
        查看完整结构化数据
        <ChevronDown
          class="h-3.5 w-3.5 text-muted-foreground transition-transform group-open:rotate-180"
          aria-hidden="true"
        />
      </summary>
      <div class="mt-2 space-y-2">
        <div class="flex justify-end">
          <Button variant="ghost" size="sm" @click="copyRaw">
            <Check v-if="copied" class="h-3.5 w-3.5 text-success" aria-hidden="true" />
            <Copy v-else class="h-3.5 w-3.5" aria-hidden="true" />
            {{ copied ? '已复制' : '复制原始完整回答' }}
          </Button>
        </div>
        <pre
          class="max-h-96 overflow-auto rounded-lg border bg-muted/30 p-3 font-mono text-[10px] leading-relaxed"
          data-final-answer-json
          >{{ pretty }}</pre>
      </div>
    </details>
  </div>
</template>
