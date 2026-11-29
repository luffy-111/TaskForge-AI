<script setup lang="ts">
import { computed } from 'vue'
import { MessageSquareQuote } from 'lucide-vue-next'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import EmptyState from '@/components/app/EmptyState.vue'
import MarkdownContent from '@/components/app/MarkdownContent.vue'
import type { TaskDetail } from '@/types/api'

const props = defineProps<{
  task: TaskDetail
}>()

const answer = computed(() => props.task.final_answer?.trim() ?? '')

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
</script>

<template>
  <Card>
    <CardHeader class="flex flex-row items-center justify-between space-y-0 border-b bg-muted/30">
      <CardTitle class="flex items-center gap-2 text-sm">
        <MessageSquareQuote class="h-4 w-4 text-primary" aria-hidden="true" />
        最终回答
      </CardTitle>
      <Badge variant="outline">任务级</Badge>
    </CardHeader>
    <CardContent class="pt-4">
      <MarkdownContent
        v-if="task.status === 'completed' && answer"
        :content="task.final_answer ?? ''"
        data-final-answer="present"
      />
      <EmptyState
        v-else
        :title="message ?? '暂无最终回答'"
        description="最终回答只来自后端 `final_answer` 字段；失败、取消或未完成状态不会生成替代内容。"
        data-final-answer="absent"
      />
    </CardContent>
  </Card>
</template>
