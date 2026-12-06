import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { AxiosError, AxiosHeaders } from 'axios'

vi.mock('@/api/auth', () => ({
  authApi: {
    login: vi.fn(),
    register: vi.fn(),
    refresh: vi.fn(),
    logout: vi.fn(),
    changePassword: vi.fn(),
  },
}))

import { authApi } from '@/api/auth'
import PasswordChangeDialog from '@/components/app/PasswordChangeDialog.vue'
import { useAuthStore } from '@/stores/auth'

const Empty = { template: '<div />' }

async function mountDialog() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const auth = useAuthStore()
  auth.accessToken = 'access-1'
  auth.refreshToken = 'refresh-1'
  auth.user = {
    id: 'user-1',
    email: 'user@example.com',
    nickname: '测试用户',
    created_at: '2026-01-01T00:00:00Z',
  }
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'home', component: Empty },
      { path: '/login', name: 'login', component: Empty },
    ],
  })
  await router.push('/')
  await router.isReady()
  const wrapper = mount(PasswordChangeDialog, {
    props: { open: true },
    global: { plugins: [pinia, router] },
    attachTo: document.body,
  })
  await nextTick()
  return { wrapper, auth, router }
}

function input(id: string): HTMLInputElement {
  return document.querySelector(`#${id}`) as HTMLInputElement
}

function submitButton(): HTMLButtonElement {
  return [...document.querySelectorAll('button')].find((button) =>
    button.textContent?.includes('确认修改'),
  ) as HTMLButtonElement
}

function setValue(element: HTMLInputElement, value: string): void {
  element.value = value
  element.dispatchEvent(new Event('input', { bubbles: true }))
}

async function fill(oldPassword: string, newPassword: string, confirm = newPassword) {
  setValue(input('old-password'), oldPassword)
  setValue(input('new-password'), newPassword)
  setValue(input('confirm-password'), confirm)
  await nextTick()
}

beforeEach(() => {
  vi.mocked(authApi.changePassword).mockReset()
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('PasswordChangeDialog', () => {
  it('validates required fields and confirmation before submitting', async () => {
    const { wrapper } = await mountDialog()
    submitButton().dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await nextTick()
    expect(document.body.textContent).toContain('请输入当前密码')
    expect(document.body.textContent).toContain('请输入新密码')
    expect(authApi.changePassword).not.toHaveBeenCalled()

    await fill('Password123', 'NewPassword456', 'DifferentPassword789')
    submitButton().dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await nextTick()
    expect(document.body.textContent).toContain('两次输入的新密码不一致')
    expect(authApi.changePassword).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('clears the local session after a successful change', async () => {
    vi.mocked(authApi.changePassword).mockResolvedValue(null)
    const { wrapper, auth, router } = await mountDialog()
    await fill('Password123', 'NewPassword456')
    submitButton().dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await vi.waitFor(() => expect(authApi.changePassword).toHaveBeenCalledTimes(1))
    await nextTick()

    expect(authApi.changePassword).toHaveBeenCalledWith('Password123', 'NewPassword456')
    expect(auth.accessToken).toBeNull()
    expect(auth.refreshToken).toBeNull()
    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe('login'))
    expect(wrapper.emitted('update:open')).toEqual([[false]])
    wrapper.unmount()
  })

  it('shows a server error and keeps the session on failure', async () => {
    vi.mocked(authApi.changePassword).mockRejectedValue(
      new AxiosError('wrong password', 'ERR_BAD_REQUEST', undefined, undefined, {
        data: { code: 40106, message: 'wrong password' },
        status: 401,
        statusText: 'Unauthorized',
        headers: new AxiosHeaders(),
        config: { headers: new AxiosHeaders() } as never,
      }),
    )
    const { wrapper, auth } = await mountDialog()
    await fill('WrongPassword1', 'NewPassword456')
    submitButton().dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await vi.waitFor(() => expect(document.body.textContent).toContain('当前密码不正确'))

    expect(auth.accessToken).toBe('access-1')
    expect(auth.refreshToken).toBe('refresh-1')
    expect(wrapper.emitted('update:open')).toBeUndefined()
    wrapper.unmount()
  })

  it('blocks a second submit while the first request is in flight', async () => {
    let resolve!: (value: null) => void
    vi.mocked(authApi.changePassword).mockReturnValue(
      new Promise<null>((done) => {
        resolve = done
      }),
    )
    const { wrapper } = await mountDialog()
    await fill('Password123', 'NewPassword456')
    const button = submitButton()
    button.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await nextTick()
    expect(button.disabled).toBe(true)
    button.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await nextTick()
    expect(authApi.changePassword).toHaveBeenCalledTimes(1)
    resolve(null)
    await nextTick()
    wrapper.unmount()
  })
})
