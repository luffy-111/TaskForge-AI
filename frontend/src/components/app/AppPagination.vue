<script setup lang="ts">
import { computed } from 'vue'
import { ChevronLeft, ChevronRight, ChevronsLeft, ChevronsRight } from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import { NativeSelect, type SelectOption } from '@/components/ui/select'
import { formatNumber } from '@/lib/format'

const props = defineProps<{
  page: number
  totalPages: number
  total: number
  pageSize: number
  pageSizeOptions: readonly number[]
}>()

const emit = defineEmits<{
  'update:page': [page: number]
  'update:pageSize': [size: number]
}>()

const start = computed(() => (props.total === 0 ? 0 : (props.page - 1) * props.pageSize + 1))
const end = computed(() => Math.min(props.page * props.pageSize, props.total))
const sizeOptions = computed<SelectOption[]>(() =>
  props.pageSizeOptions.map((size) => ({ value: String(size), label: `${size} 条/页` })),
)
const canPrev = computed(() => props.page > 1)
const canNext = computed(() => props.page < Math.max(1, props.totalPages))
</script>

<template>
  <div class="flex flex-col gap-3 border-t pt-4 sm:flex-row sm:items-center sm:justify-between">
    <div class="flex items-center gap-3 text-xs text-muted-foreground">
      <span>
        <template v-if="total > 0">
          第 {{ formatNumber(start) }}–{{ formatNumber(end) }} 条，共 {{ formatNumber(total) }} 条
        </template>
        <template v-else>暂无数据</template>
      </span>
      <div class="hidden sm:block">
        <NativeSelect
          :model-value="String(pageSize)"
          :options="sizeOptions"
          aria-label="每页条数"
          @update:model-value="emit('update:pageSize', Number($event))"
        />
      </div>
    </div>

    <div class="flex items-center justify-between gap-2 sm:justify-end">
      <span class="text-xs text-muted-foreground">
        第 {{ formatNumber(page) }} / {{ formatNumber(Math.max(1, totalPages)) }} 页
      </span>
      <div class="flex items-center gap-1">
        <Button
          variant="outline"
          size="icon"
          aria-label="第一页"
          :disabled="!canPrev"
          @click="emit('update:page', 1)"
        >
          <ChevronsLeft class="h-4 w-4" aria-hidden="true" />
        </Button>
        <Button
          variant="outline"
          size="icon"
          aria-label="上一页"
          :disabled="!canPrev"
          @click="emit('update:page', page - 1)"
        >
          <ChevronLeft class="h-4 w-4" aria-hidden="true" />
        </Button>
        <Button
          variant="outline"
          size="icon"
          aria-label="下一页"
          :disabled="!canNext"
          @click="emit('update:page', page + 1)"
        >
          <ChevronRight class="h-4 w-4" aria-hidden="true" />
        </Button>
        <Button
          variant="outline"
          size="icon"
          aria-label="最后一页"
          :disabled="!canNext"
          @click="emit('update:page', Math.max(1, totalPages))"
        >
          <ChevronsRight class="h-4 w-4" aria-hidden="true" />
        </Button>
      </div>
    </div>
  </div>
</template>
