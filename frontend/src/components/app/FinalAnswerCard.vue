<script setup lang="ts">
import { computed } from 'vue'
import { Copy, FileJson, MessageSquareQuote } from 'lucide-vue-next'
import { toast } from 'vue-sonner'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import EmptyState from '@/components/app/EmptyState.vue'
import MarkdownContent from '@/components/app/MarkdownContent.vue'
import StructuredFinalAnswer from '@/components/app/StructuredFinalAnswer.vue'
import { parseFinalAnswer } from '@/lib/finalAnswer'
import type { TaskDetail } from '@/types/api'

const props = defineProps<{
  task: TaskDetail
}>()

const answer = computed(() => props.task.final_answer?.trim() ?? '')
const rawAnswer = computed(() => props.task.final_answer ?? '')
const structured = computed(() => parseFinalAnswer(props.task.final_answer))

/**
 * 面向用户的可读结果：结构化回答优先使用后端的 answer_basis / summary，
 * 其余情况保留原始 Markdown 或纯文本结构，不自行改写语义。
 */
const readableAnswer = computed(() => {
  if (!answer.value) {
    return ''
  }
  const parsed = structured.value
  if (!parsed) {
    return rawAnswer.value
  }
  const parts: string[] = []
  if (parsed.verification.answerBasis.length > 0) {
    parts.push(parsed.verification.answerBasis.join('\n'))
  }
  if (parsed.verification.summary) {
    parts.push(parsed.verification.summary)
  }
  return parts.length > 0 ? parts.join('\n\n') : rawAnswer.value
})

const message = computed<string | null>(() => {
  if (props.task.status === 'completed') {
    return answer.value ? null : '后端未返回最终回答。'
  }
  if (props.task.status === 'failed') {
    return '任务执行失败，没有生成最终回答。'
  }
  if (props.task.status === 'cancelled') {
    return '任务已取消，没有生成最终回答。'
  }
  return '任务尚未进入终态，暂无最终回答。'
})

async function copyText(text: string, successMessage: string): Promise<void> {
  if (!text) {
    return
  }
  try {
    await navigator.clipboard.writeText(text)
    toast.success(successMessage)
  } catch {
    toast.error('复制失败，请手动选择文本复制。')
  }
}

function copyReadable(): Promise<void> {
  return copyText(readableAnswer.value, '已复制任务结果。')
}

function copyRaw(): Promise<void> {
  return copyText(rawAnswer.value, '已复制原始回答。')
}
</script>

<template>
  <Card data-final-answer-card>
    <CardHeader class="flex flex-row items-center justify-between space-y-0 border-b bg-muted/30">
      <CardTitle class="flex items-center gap-2 text-sm">
        <MessageSquareQuote class="h-4 w-4 text-primary" aria-hidden="true" />
        最终回答
      </CardTitle>
      <Badge variant="outline">任务级</Badge>
    </CardHeader>
    <CardContent class="pt-4">
      <div
        v-if="task.status === 'completed' && answer"
        class="mb-3 flex flex-wrap items-center justify-end gap-2"
        data-final-answer-actions
      >
        <Button variant="outline" size="sm" :disabled="!readableAnswer" @click="copyReadable">
          <Copy class="h-3.5 w-3.5" aria-hidden="true" />
          复制任务结果
        </Button>
        <Button variant="ghost" size="sm" :disabled="!rawAnswer" @click="copyRaw">
          <FileJson class="h-3.5 w-3.5" aria-hidden="true" />
          复制原始回答
        </Button>
      </div>
      <div v-if="task.status === 'completed' && answer" data-final-answer="present">
        <StructuredFinalAnswer
          v-if="structured"
          :answer="structured"
          :raw="task.final_answer ?? ''"
        />
        <MarkdownContent v-else :content="task.final_answer ?? ''" :show-copy="false" />
        <p class="mt-4 border-t pt-3 text-[10px] leading-relaxed text-muted-foreground">
          任务级最终回答，不随选中 Run 变化；Run Token 与执行记录以当前选中 Run 为准。
          结构化视图只展示后端已返回的字段，不补造结果。
        </p>
      </div>
      <EmptyState
        v-else
        :title="message ?? '暂无最终回答'"
        description="最终回答只来自后端 `final_answer` 字段；失败、取消或未完成状态不会生成替代内容。"
        data-final-answer="absent"
      />
    </CardContent>
  </Card>
</template>
