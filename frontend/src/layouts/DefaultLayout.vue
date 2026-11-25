<script setup lang="ts">
import { useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const router = useRouter()

async function onLogout(): Promise<void> {
  await auth.logout()
  await router.push({ name: 'login' })
}
</script>

<template>
  <el-container class="layout">
    <el-header class="header">
      <div class="brand">TaskForge AI</div>
      <div class="actions">
        <span class="user">{{ auth.user?.email }}</span>
        <el-button text type="primary" @click="onLogout">退出登录</el-button>
      </div>
    </el-header>
    <el-main>
      <router-view />
    </el-main>
  </el-container>
</template>

<style scoped>
.layout {
  min-height: 100%;
}
.header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  border-bottom: 1px solid var(--el-border-color);
}
.brand {
  font-weight: 600;
  font-size: 18px;
}
.actions {
  display: flex;
  align-items: center;
  gap: 12px;
}
.user {
  color: var(--el-text-color-secondary);
  font-size: 14px;
}
</style>