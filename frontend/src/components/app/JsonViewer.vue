<script setup lang="ts">
import { computed, ref } from 'vue'
import { Check, ChevronDown, ChevronRight, Copy, FileJson } from 'lucide-vue-next'
import { toast } from 'vue-sonner'
import { Button } from '@/components/ui/button'

const props = withDefaults(
  defineProps<{
    value: unknown
    label?: string
    emptyText?: string
    defaultOpen?: boolean
  }>(),
  {
    label: 'JSON',
    emptyText: '后端未公开可展示的字段。',
    defaultOpen: false,
  },
)

const open = ref(props.defaultOpen)
const copied = ref(false)

const text = computed(() => {
  const value = props.value
  if (value === null || value === undefined) {
    return null
  }
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return '[无法序列化的数据]'
  }
})

const isEmptyObject = computed(
  () =>
    text.value === '{}' ||
    text.value === '[]' ||
    (typeof props.value === 'object' &&
      props.value !== null &&
      Object.keys(props.value).length === 0),
)

const summary = computed(() => {
  if (text.value === null) {
    return 'null'
  }
  if (isEmptyObject.value) {
    return text.value === '[]' ? '[]' : '{}'
  }
  return `${text.value.split('\n').length} 行`
})

async function copy(): Promise<void> {
  if (text.value === null) {
    return
  }
  try {
    await navigator.clipboard.writeText(text.value)
    copied.value = true
    toast.success('已复制公开 JSON 数据。')
    window.setTimeout(() => {
      copied.value = false
    }, 1500)
  } catch {
    toast.error('复制失败，请手动选择文本复制。')
  }
}
</script>

<template>
  <div class="rounded-lg border bg-muted/20">
    <div class="flex items-center gap-2 px-3 py-2">
      <button
        type="button"
        class="inline-flex min-w-0 items-center gap-1.5 rounded-md text-left text-[11px] font-medium text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        :aria-expanded="open"
        @click="open = !open"
      >
        <ChevronDown v-if="open" class="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
        <ChevronRight v-else class="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
        <FileJson class="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
        <span class="truncate">{{ label }}</span>
        <span class="shrink-0 font-normal text-muted-foreground/70">· {{ summary }}</span>
      </button>
      <Button
        v-if="text !== null"
        variant="ghost"
        size="icon"
        class="ml-auto h-7 w-7 shrink-0"
        :aria-label="`复制${label}`"
        @click="copy"
      >
        <Check v-if="copied" class="h-3.5 w-3.5 text-success" aria-hidden="true" />
        <Copy v-else class="h-3.5 w-3.5" aria-hidden="true" />
      </Button>
    </div>

    <div v-if="open" class="border-t px-3 py-2">
      <p
        v-if="text === null || isEmptyObject"
        class="text-[11px] leading-relaxed text-muted-foreground"
      >
        {{ emptyText }}
      </p>
      <pre
        v-else
        class="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-md bg-background/80 p-2.5 font-mono text-[11px] leading-relaxed text-foreground"
        data-json-body
        >{{ text }}</pre>
    </div>
  </div>
</template>
