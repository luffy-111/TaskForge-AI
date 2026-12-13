import axios, { type AxiosError } from 'axios'
import type { ApiErrorBody } from '@/types/api'

const CODE_MESSAGES: Record<number, string> = {
  40001: '请求参数不合法，请检查后重试。',
  40101: '登录状态已失效，请重新登录。',
  40102: '登录状态已过期，请重新登录。',
  40103: '登录状态无效，请重新登录。',
  40104: '登录已过期，请重新登录。',
  40105: '账户已被锁定，请稍后重试。',
  40106: '邮箱或密码错误。',
  40301: '没有权限执行此操作。',
  40302: '当前环境已关闭公开注册，请联系管理员开通账号。',
  40401: '资源不存在或无权访问。',
  40901: '资源已存在或数量达到上限。',
  40902: '当前状态不允许此操作，请刷新后重试。',
  40904: '相同幂等键被用于不同请求。',
  40905: '该任务已删除，不能使用原幂等键重新创建；请刷新后使用新的请求。',
  41301: '提交内容过大，请精简后重试。',
  42201: '输入内容不合法，请检查后重试。',
  42901: '请求过于频繁，请稍后重试。',
  42902: '同时执行的任务已达上限，请稍后重试。',
  42903: '待执行任务已达个人上限，请等待队列释放后重试。',
  42904: '待执行任务已达系统上限，请稍后重试。',
  50001: '服务内部错误，请稍后重试。',
  50301: '服务暂不可用，请稍后重试。',
}

const STATUS_MESSAGES: Record<number, string> = {
  400: '请求参数不合法，请检查后重试。',
  401: '登录状态已失效，请重新登录。',
  403: '没有权限执行此操作，或账户状态受限。',
  404: '资源不存在或无权访问。',
  409: '操作与当前状态冲突，请刷新后重试。',
  422: '提交内容未通过校验，请检查后重试。',
  429: '请求过于频繁，请稍后重试。',
  503: '服务暂不可用，请稍后重试。',
}

export function isAxiosError(error: unknown): error is AxiosError<ApiErrorBody> {
  return axios.isAxiosError(error)
}

/** 主动取消（切换 Task/Run、卸载页面）不得展示为业务错误。 */
export function isCanceled(error: unknown): boolean {
  return axios.isCancel(error)
}

export function isNetworkError(error: unknown): boolean {
  return isAxiosError(error) && !error.response
}

export function errorMessage(error: unknown, fallback = '操作失败，请稍后重试。'): string {
  if (isAxiosError(error)) {
    if (!error.response) {
      return '无法连接服务，请检查网络或稍后重试。'
    }
    const body = error.response.data
    if (body && typeof body === 'object' && typeof body.code === 'number') {
      const byCode = CODE_MESSAGES[body.code]
      if (byCode) {
        return byCode
      }
    }
    return STATUS_MESSAGES[error.response.status] ?? fallback
  }
  return fallback
}

export function isUnauthorized(error: unknown): boolean {
  return isAxiosError(error) && error.response?.status === 401
}

export function isForbidden(error: unknown): boolean {
  return isAxiosError(error) && error.response?.status === 403
}

export function isValidationError(error: unknown): boolean {
  return isAxiosError(error) && error.response?.status === 422
}
