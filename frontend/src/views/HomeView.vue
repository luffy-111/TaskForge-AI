<script setup lang="ts">
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
</script>

<template>
  <div class="home">
    <el-card>
      <template #header>工作台</template>
      <p>欢迎，{{ auth.user?.email }}。</p>
      <el-alert
        type="info"
        :closable="false"
        title="任务工作台将在后续批次实现（Phase 01 Batch 02 起）。"
      />
    </el-card>
  </div>
</template>

<style scoped>
.home {
  max-width: 960px;
  margin: 0 auto;
}
</style>