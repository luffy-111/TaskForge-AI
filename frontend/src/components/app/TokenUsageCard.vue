<script setup lang="ts">
import { computed } from 'vue'
import { Coins } from 'lucide-vue-next'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { formatNumber } from '@/lib/format'
import type { RunTokenUsage } from '@/types/api'

const props = withDefaults(
  defineProps<{
    usage: RunTokenUsage | null
    runNumber?: number | null
  }>(),
  { runNumber: null },
)

interface TokenRow {
  key: keyof RunTokenUsage
  label: string
  value: number | null
}

const rows = computed<TokenRow[]>(() => [
  { key: 'prompt_tokens', label: '输入 Token', value: props.usage?.prompt_tokens ?? null },
  { key: 'completion_tokens', label: '输出 Token', value: props.usage?.completion_tokens ?? null },
  { key: 'total_tokens', label: '总 Token', value: props.usage?.total_tokens ?? null },
])

const available = computed(() => props.usage !== null)
</script>

<template>
  <Card data-token-card>
    <CardHeader class="flex flex-row items-center justify-between space-y-0 border-b bg-muted/30">
      <CardTitle class="flex items-center gap-2 text-sm">
        <Coins class="h-4 w-4 text-primary" aria-hidden="true" />
        Token 用量
      </CardTitle>
      <Badge variant="outline">
        {{ runNumber === null ? '本次运行' : `运行 #${runNumber}` }}
      </Badge>
    </CardHeader>
    <CardContent class="space-y-3 pt-4">
      <div class="grid grid-cols-3 gap-2">
        <div
          v-for="row in rows"
          :key="row.key"
          class="rounded-lg border bg-background px-3 py-2"
          :data-token="row.key"
          :data-token-value="row.value === null ? 'unknown' : row.value"
        >
          <p class="text-[10px] font-medium text-muted-foreground">{{ row.label }}</p>
          <p class="mt-0.5 text-sm font-semibold tabular-nums">
            {{ row.value === null ? '未知' : formatNumber(row.value) }}
          </p>
        </div>
      </div>
      <p v-if="!available" class="text-[11px] leading-relaxed text-muted-foreground">
        后端未提供本次运行的 Token 用量；未知值不会显示为 0，也不是任务全生命周期汇总。
      </p>
      <p v-else class="text-[11px] leading-relaxed text-muted-foreground">
        仅代表当前选中 Run 的公开用量，不是任务全生命周期汇总；未知字段显示“未知”，真实 0 保留为 0。
      </p>
    </CardContent>
  </Card>
</template>
