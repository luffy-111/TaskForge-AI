import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import { createPinia, setActivePinia } from 'pinia'
import { AxiosError } from 'axios'
import type { LoginResult } from '@/types/api'

vi.mock('@/api/auth', () => ({
  authApi: {
    login: vi.fn(),
    register: vi.fn(),
    refresh: vi.fn(),
    logout: vi.fn(),
  },
}))

import { authApi } from '@/api/auth'
import LoginView from '@/views/LoginView.vue'
import { useAuthStore } from '@/stores/auth'

const loginResult: LoginResult = {
  access_token: 'memory-access-token',
  refresh_token: 'memory-refresh-token',
  token_type: 'Bearer',
  expires_in: 900,
  user: {
    id: 'user-1',
    email: 'user@example.com',
    nickname: '测试用户',
    created_at: '2026-11-29T06:00:00Z',
  },
}

function httpError(status: number, code: number): AxiosError {
  const error = new AxiosError('request failed')
  error.response = {
    status,
    statusText: '',
    headers: {},
    config: { headers: {} },
    data: { code, message: 'request failed' },
  } as never
  return error
}

async function mountLogin(path = '/login') {
  const pinia = createPinia()
  setActivePinia(pinia)
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/login', name: 'login', component: LoginView },
      { path: '/', name: 'home', component: { template: '<div>工作台</div>' } },
      { path: '/tasks', name: 'tasks', component: { template: '<div>任务</div>' } },
    ],
  })
  await router.push(path)
  await router.isReady()
  const wrapper = mount(LoginView, {
    global: { plugins: [pinia, router], stubs: { RouterLink: true } },
  })
  await flushPromises()
  return { wrapper, router, auth: useAuthStore() }
}

async function fillAndSubmit(
  wrapper: Awaited<ReturnType<typeof mountLogin>>['wrapper'],
  email = 'user@example.com',
  password = 'Pass1234',
): Promise<void> {
  await wrapper.find('#email').setValue(email)
  await wrapper.find('#password').setValue(password)
  await wrapper.find('form').trigger('submit')
  await flushPromises()
}

beforeEach(() => {
  vi.mocked(authApi.login).mockReset()
  vi.mocked(authApi.register).mockReset()
  vi.mocked(authApi.login).mockResolvedValue(loginResult)
  vi.mocked(authApi.register).mockResolvedValue({
    id: 'user-1',
    email: 'user@example.com',
    nickname: '测试用户',
    created_at: '2026-11-29T06:00:00Z',
  })
})

describe('LoginView', () => {
  it('validates email and password before calling the API', async () => {
    const { wrapper } = await mountLogin()
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain('请输入邮箱。')
    expect(wrapper.text()).toContain('请输入密码。')
    expect(authApi.login).not.toHaveBeenCalled()
  })

  it('logs in, keeps tokens in memory only and follows a safe internal redirect', async () => {
    const { wrapper, router, auth } = await mountLogin('/login?redirect=/tasks')
    await fillAndSubmit(wrapper)
    expect(authApi.login).toHaveBeenCalledWith({ email: 'user@example.com', password: 'Pass1234' })
    expect(auth.accessToken).toBe('memory-access-token')
    expect(router.currentRoute.value.fullPath).toBe('/tasks')
    expect(localStorage.getItem('access_token')).toBeNull()
    expect(localStorage.getItem('refresh_token')).toBeNull()
    expect(sessionStorage.length).toBe(0)
  })

  it('refuses an unsafe external redirect', async () => {
    const { wrapper, router, auth } = await mountLogin('/login?redirect=//evil.example.com')
    await fillAndSubmit(wrapper)
    expect(auth.accessToken).toBe('memory-access-token')
    expect(router.currentRoute.value.fullPath).toBe('/')
  })

  it('shows a safe login error and keeps the form usable', async () => {
    vi.mocked(authApi.login).mockRejectedValue(httpError(401, 40106))
    const { wrapper, auth } = await mountLogin()
    await fillAndSubmit(wrapper, 'user@example.com', 'wrong-password')
    expect(wrapper.text()).toContain('邮箱或密码错误')
    expect(auth.accessToken).toBeNull()
  })

  it('registers without auto-login and returns to login mode', async () => {
    const { wrapper } = await mountLogin()
    await wrapper.findAll('button[role="tab"]')[1]!.trigger('click')
    await flushPromises()
    await wrapper.find('#email').setValue('new@example.com')
    await wrapper.find('#password').setValue('Pass1234')
    await wrapper.find('#nickname').setValue('新用户')
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(authApi.register).toHaveBeenCalledWith({
      email: 'new@example.com',
      password: 'Pass1234',
      nickname: '新用户',
    })
    expect(wrapper.text()).toContain('欢迎回来')
  })

  it('disables the submit button while the request is in flight', async () => {
    let resolveLogin: ((value: LoginResult) => void) | undefined
    vi.mocked(authApi.login).mockImplementation(
      () =>
        new Promise<LoginResult>((resolve) => {
          resolveLogin = resolve
        }),
    )
    const { wrapper } = await mountLogin()
    await wrapper.find('#email').setValue('user@example.com')
    await wrapper.find('#password').setValue('Pass1234')
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(wrapper.find('button[type=submit]').attributes('aria-busy')).toBe('true')
    resolveLogin?.(loginResult)
    await flushPromises()
  })

  it('shows the registration-disabled message on 403 / 40302 without stack traces', async () => {
    vi.mocked(authApi.register).mockRejectedValue(httpError(403, 40302))
    const { wrapper } = await mountLogin()
    await wrapper.findAll('button[role="tab"]')[1]!.trigger('click')
    await flushPromises()
    await wrapper.find('#email').setValue('blocked@example.com')
    await wrapper.find('#password').setValue('Pass1234')
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain('当前环境已关闭公开注册，请联系管理员开通账号。')
    expect(wrapper.text()).not.toContain('AxiosError')
    expect(wrapper.text()).not.toContain('stack')
  })

  it('does not misreport generic 403 / 40301 errors as registration disabled', async () => {
    vi.mocked(authApi.register).mockRejectedValue(httpError(403, 40301))
    const { wrapper } = await mountLogin()
    await wrapper.findAll('button[role="tab"]')[1]!.trigger('click')
    await flushPromises()
    await wrapper.find('#email').setValue('other@example.com')
    await wrapper.find('#password').setValue('Pass1234')
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain('没有权限执行此操作。')
    expect(wrapper.text()).not.toContain('已关闭公开注册')
  })

  it('keeps normal login working after a registration-disabled error', async () => {
    vi.mocked(authApi.register).mockRejectedValue(httpError(403, 40302))
    const { wrapper, router, auth } = await mountLogin()
    await wrapper.findAll('button[role="tab"]')[1]!.trigger('click')
    await flushPromises()
    await fillAndSubmit(wrapper, 'blocked@example.com', 'Pass1234')
    expect(wrapper.text()).toContain('当前环境已关闭公开注册，请联系管理员开通账号。')

    await wrapper.findAll('button[role="tab"]')[0]!.trigger('click')
    await flushPromises()
    await fillAndSubmit(wrapper, 'user@example.com', 'Pass1234')
    expect(auth.accessToken).toBe('memory-access-token')
    expect(router.currentRoute.value.fullPath).toBe('/')
  })

  it('offers the theme control and memory-only session copy', async () => {
    const { wrapper } = await mountLogin()
    expect(wrapper.find('[role="radiogroup"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('会话令牌仅保存在当前页面内存中')
    expect(wrapper.text()).toContain('Token 仅存内存')
  })
})
