<script setup lang="ts">
import { computed, ref } from 'vue'
import { Check, Copy } from 'lucide-vue-next'
import { toast } from 'vue-sonner'
import { Button } from '@/components/ui/button'
import { renderMarkdown } from '@/lib/markdown'

const props = withDefaults(
  defineProps<{
    content: string
    copyLabel?: string
    showCopy?: boolean
  }>(),
  { copyLabel: '复制完整回答', showCopy: true },
)

const copied = ref(false)
const html = computed(() => renderMarkdown(props.content))

async function copy(): Promise<void> {
  try {
    await navigator.clipboard.writeText(props.content)
    copied.value = true
    toast.success('已复制完整回答。')
    window.setTimeout(() => {
      copied.value = false
    }, 1500)
  } catch {
    toast.error('复制失败，请手动选择文本复制。')
  }
}
</script>

<template>
  <div class="space-y-2">
    <div v-if="showCopy" class="flex items-center justify-end">
      <Button variant="ghost" size="sm" @click="copy">
        <Check v-if="copied" class="h-3.5 w-3.5 text-success" aria-hidden="true" />
        <Copy v-else class="h-3.5 w-3.5" aria-hidden="true" />
        {{ copied ? '已复制' : copyLabel }}
      </Button>
    </div>
    <!-- v-html 仅接收 lib/markdown.ts 的受控输出：原始 HTML 已转义、链接已过滤。 -->
    <!-- eslint-disable-next-line vue/no-v-html -->
    <div class="markdown-body text-sm text-foreground" data-markdown-body v-html="html" />
  </div>
</template>

<style scoped>
.markdown-body {
  overflow-wrap: anywhere;
}

.markdown-body :deep(p) {
  @apply my-2 leading-relaxed;
}

.markdown-body :deep(h1),
.markdown-body :deep(h2),
.markdown-body :deep(h3),
.markdown-body :deep(h4) {
  @apply mt-4 mb-2 font-semibold tracking-tight first:mt-0;
}

.markdown-body :deep(h1) {
  @apply text-lg;
}

.markdown-body :deep(h2) {
  @apply text-base;
}

.markdown-body :deep(h3),
.markdown-body :deep(h4) {
  @apply text-sm;
}

.markdown-body :deep(ul),
.markdown-body :deep(ol) {
  @apply my-2 space-y-1 pl-5;
}

.markdown-body :deep(ul) {
  @apply list-disc;
}

.markdown-body :deep(ol) {
  @apply list-decimal;
}

.markdown-body :deep(a) {
  @apply text-primary underline underline-offset-2;
}

.markdown-body :deep(code) {
  @apply rounded bg-muted px-1 py-0.5 font-mono text-[12px];
}

.markdown-body :deep(pre) {
  @apply my-3 max-h-96 overflow-auto rounded-lg border bg-muted/40 p-3;
}

.markdown-body :deep(pre code) {
  @apply bg-transparent p-0 text-[11px] leading-relaxed;
}

.markdown-body :deep(blockquote) {
  @apply my-3 border-l-2 border-border pl-3 text-muted-foreground;
}

.markdown-body :deep(table) {
  @apply my-3 block w-full overflow-x-auto border-collapse text-xs;
}

.markdown-body :deep(th),
.markdown-body :deep(td) {
  @apply border border-border px-2 py-1 text-left;
}
</style>
