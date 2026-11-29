import 'axios'

declare module 'axios' {
  export interface AxiosRequestConfig {
    /** 不注入 Authorization，用于登录/刷新等公开端点。 */
    skipAuth?: boolean
    /** 该请求的 401 不触发 refresh，避免递归。 */
    skipAuthRefresh?: boolean
    /** 不在全局拦截器弹出错误提示，由调用方自行处理。 */
    silent?: boolean
    /** 内部标记：每个请求最多进行一次认证恢复重试。 */
    _authRetried?: boolean
  }

  export interface InternalAxiosRequestConfig {
    skipAuth?: boolean
    skipAuthRefresh?: boolean
    silent?: boolean
    _authRetried?: boolean
  }
}
