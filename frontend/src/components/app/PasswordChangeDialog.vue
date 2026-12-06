<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { KeyRound } from 'lucide-vue-next'
import { toast } from 'vue-sonner'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { useAuthStore } from '@/stores/auth'
import { errorMessage, isAxiosError } from '@/lib/errors'

const props = defineProps<{
  open: boolean
}>()

const emit = defineEmits<{
  'update:open': [value: boolean]
}>()

const auth = useAuthStore()
const router = useRouter()

const form = reactive({
  oldPassword: '',
  newPassword: '',
  confirmPassword: '',
})
const errors = reactive({
  oldPassword: '',
  newPassword: '',
  confirmPassword: '',
})
const submitting = ref(false)
const serverError = ref<string | null>(null)

const canSubmit = computed(() => !submitting.value)

watch(
  () => props.open,
  (open) => {
    if (open) {
      form.oldPassword = ''
      form.newPassword = ''
      form.confirmPassword = ''
      errors.oldPassword = ''
      errors.newPassword = ''
      errors.confirmPassword = ''
      serverError.value = null
    }
  },
)

function validate(): boolean {
  errors.oldPassword = ''
  errors.newPassword = ''
  errors.confirmPassword = ''
  if (!form.oldPassword) {
    errors.oldPassword = '请输入当前密码。'
  }
  if (!form.newPassword) {
    errors.newPassword = '请输入新密码。'
  } else if (form.newPassword.length < 8) {
    errors.newPassword = '新密码至少需要 8 个字符。'
  } else if (!/[A-Za-z]/.test(form.newPassword) || !/\d/.test(form.newPassword)) {
    errors.newPassword = '新密码必须同时包含字母与数字。'
  }
  if (!form.confirmPassword) {
    errors.confirmPassword = '请再次输入新密码。'
  } else if (form.confirmPassword !== form.newPassword) {
    errors.confirmPassword = '两次输入的新密码不一致。'
  }
  return !errors.oldPassword && !errors.newPassword && !errors.confirmPassword
}

function close(): void {
  if (!submitting.value) {
    emit('update:open', false)
  }
}

function onOpenChange(value: boolean): void {
  if (value || !submitting.value) {
    emit('update:open', value)
  }
}

function changeErrorMessage(cause: unknown): string {
  if (isAxiosError(cause) && cause.response?.data?.code === 40106) {
    return '当前密码不正确。'
  }
  return errorMessage(cause, '密码修改失败，请稍后重试。')
}

async function onSubmit(): Promise<void> {
  serverError.value = null
  if (!validate() || !canSubmit.value) {
    return
  }
  submitting.value = true
  try {
    await auth.changePassword(form.oldPassword, form.newPassword)
    emit('update:open', false)
    toast.success('密码已修改，所有设备已退出，请使用新密码重新登录。')
    await router.push({ name: 'login' })
  } catch (cause) {
    serverError.value = changeErrorMessage(cause)
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <Dialog
    :open="open"
    title="修改密码"
    description="修改成功后，所有设备上的会话都会立即失效，需要使用新密码重新登录。"
    size="sm"
    data-password-change-dialog
    @update:open="onOpenChange"
  >
    <form class="space-y-4" novalidate @submit.prevent="onSubmit">
      <div class="space-y-1.5">
        <label for="old-password" class="text-sm font-medium">当前密码</label>
        <Input
          id="old-password"
          v-model="form.oldPassword"
          type="password"
          autocomplete="current-password"
          :disabled="submitting"
          :aria-invalid="Boolean(errors.oldPassword)"
        />
        <p v-if="errors.oldPassword" class="text-xs text-destructive" role="alert">
          {{ errors.oldPassword }}
        </p>
      </div>

      <div class="space-y-1.5">
        <label for="new-password" class="text-sm font-medium">新密码</label>
        <Input
          id="new-password"
          v-model="form.newPassword"
          type="password"
          autocomplete="new-password"
          :disabled="submitting"
          :aria-invalid="Boolean(errors.newPassword)"
        />
        <p v-if="errors.newPassword" class="text-xs text-destructive" role="alert">
          {{ errors.newPassword }}
        </p>
        <p v-else class="text-[11px] text-muted-foreground">
          至少 8 个字符，且同时包含字母与数字。
        </p>
      </div>

      <div class="space-y-1.5">
        <label for="confirm-password" class="text-sm font-medium">确认新密码</label>
        <Input
          id="confirm-password"
          v-model="form.confirmPassword"
          type="password"
          autocomplete="new-password"
          :disabled="submitting"
          :aria-invalid="Boolean(errors.confirmPassword)"
        />
        <p v-if="errors.confirmPassword" class="text-xs text-destructive" role="alert">
          {{ errors.confirmPassword }}
        </p>
      </div>

      <p
        v-if="serverError"
        class="rounded-lg border border-destructive/25 bg-destructive/5 px-3 py-2 text-xs text-destructive"
        role="alert"
      >
        {{ serverError }}
      </p>

      <div class="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button variant="ghost" type="button" :disabled="submitting" @click="close"> 取消 </Button>
        <Button type="submit" :loading="submitting" :disabled="!canSubmit">
          <KeyRound v-if="!submitting" class="h-4 w-4" aria-hidden="true" />
          确认修改
        </Button>
      </div>
    </form>
  </Dialog>
</template>
