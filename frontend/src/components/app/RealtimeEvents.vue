<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'
import { Activity, ArrowDownToLine, Pause } from 'lucide-vue-next'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { PUBLIC_EVENT_LABELS } from '@/lib/labels'
import type { RecentRealtimeEvent } from '@/stores/runStream'

const props = defineProps<{
  events: RecentRealtimeEvent[]
}>()

const follow = ref(true)
const scroller = ref<HTMLElement | null>(null)

async function scrollToLatest(): Promise<void> {
  await nextTick()
  const element = scroller.value
  if (element) {
    element.scrollTop = element.scrollHeight
  }
}

function toggleFollow(): void {
  follow.value = !follow.value
  if (follow.value) {
    void scrollToLatest()
  }
}

function timeText(receivedAt: number): string {
  return new Date(receivedAt).toLocaleTimeString('zh-CN', { hour12: false })
}

watch(
  () => props.events.at(-1)?.id ?? 0,
  () => {
    if (follow.value) {
      void scrollToLatest()
    }
  },
)
</script>

<template>
  <Card data-realtime-events :data-follow="follow ? 'on' : 'off'">
    <CardHeader
      class="flex flex-row items-center justify-between space-y-0 border-b bg-muted/30 py-3"
    >
      <CardTitle class="flex items-center gap-2 text-sm">
        <Activity class="h-4 w-4 text-muted-foreground" aria-hidden="true" />
        公开实时事件
      </CardTitle>
      <button
        type="button"
        class="inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-[11px] transition-colors hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        :aria-pressed="follow"
        data-follow-toggle
        @click="toggleFollow"
      >
        <ArrowDownToLine v-if="follow" class="h-3 w-3" aria-hidden="true" />
        <Pause v-else class="h-3 w-3" aria-hidden="true" />
        {{ follow ? '跟随最新' : '已暂停跟随' }}
      </button>
    </CardHeader>
    <CardContent class="pt-3">
      <ol
        ref="scroller"
        class="max-h-56 space-y-1.5 overflow-y-auto pr-1"
        aria-live="polite"
        aria-label="公开实时事件列表"
      >
        <li
          v-for="event in events"
          :key="event.id"
          class="flex items-center gap-2 rounded-md bg-muted/40 px-2 py-1.5 text-[11px]"
          :data-event-id="event.id"
          :data-event-name="event.event"
        >
          <Badge variant="outline" class="font-mono">#{{ event.id }}</Badge>
          <span class="font-medium">{{ PUBLIC_EVENT_LABELS[event.event] }}</span>
          <span class="ml-auto tabular-nums text-muted-foreground">
            {{ timeText(event.receivedAt) }}
          </span>
        </li>
      </ol>
      <p class="mt-2 text-[10px] leading-relaxed text-muted-foreground">
        仅显示服务端公开投影的实时事件；执行步骤、工具结果、Token 与最终回答始终以权威 REST
        数据为准。内存只保留最近 100 条事件。
      </p>
    </CardContent>
  </Card>
</template>
