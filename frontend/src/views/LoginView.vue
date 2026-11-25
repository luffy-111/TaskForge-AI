<script setup lang="ts">
import { reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const router = useRouter()
const route = useRoute()

const mode = ref<'login' | 'register'>('login')
const loading = ref(false)
const form = reactive({ email: '', password: '', nickname: '' })

async function onSubmit(): Promise<void> {
  loading.value = true
  try {
    if (mode.value === 'register') {
      await auth.register({
        email: form.email,
        password: form.password,
        nickname: form.nickname || undefined,
      })
      ElMessage.success('注册成功，请登录')
      mode.value = 'login'
      return
    }
    await auth.login(form.email, form.password)
    const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : '/'
    await router.push(redirect)
  } catch {
    // Errors are surfaced by the shared axios interceptor.
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="auth-page">
    <el-card class="auth-card">
      <template #header>
        <div class="title">TaskForge AI</div>
      </template>
      <el-form label-position="top" @submit.prevent="onSubmit">
        <el-form-item label="邮箱">
          <el-input v-model="form.email" type="email" autocomplete="email" />
        </el-form-item>
        <el-form-item label="密码">
          <el-input
            v-model="form.password"
            type="password"
            show-password
            autocomplete="current-password"
          />
        </el-form-item>
        <el-form-item v-if="mode === 'register'" label="昵称">
          <el-input v-model="form.nickname" maxlength="100" />
        </el-form-item>
        <el-button type="primary" native-type="submit" :loading="loading" class="submit">
          {{ mode === 'login' ? '登录' : '注册' }}
        </el-button>
      </el-form>
      <div class="switch">
        <el-button text type="primary" @click="mode = mode === 'login' ? 'register' : 'login'">
          {{ mode === 'login' ? '没有账号？注册' : '已有账号？登录' }}
        </el-button>
      </div>
    </el-card>
  </div>
</template>

<style scoped>
.auth-page {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 100%;
  background: var(--el-fill-color-light);
}
.auth-card {
  width: 380px;
}
.title {
  font-size: 20px;
  font-weight: 600;
}
.submit {
  width: 100%;
}
.switch {
  margin-top: 12px;
  text-align: center;
}
</style>