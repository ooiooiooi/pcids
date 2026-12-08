/**
 * API 服务封装
 */
import axios, { AxiosInstance, type AxiosRequestConfig } from 'axios'
import { message } from 'antd'
import { resolveBackendServiceErrorFromAxios, notifyBackendServiceError } from './backendErrorCenter'
import { API_BASE_URL } from './backendRuntime'
import { createSessionExpiryHandler } from './sessionExpiry'

const sessionExpiry = createSessionExpiryHandler({
  getToken: () => localStorage.getItem('token'),
  clearCredentials: () => {
    localStorage.removeItem('token')
    localStorage.removeItem('user')
    localStorage.removeItem('username')
  },
  redirect: () => {
    if (!window.location.hash.startsWith('#/login')) {
      window.location.replace('#/login')
    }
  },
  notify: (text) => { message.error(text) },
})

function formatValidationErrorDetail(detail: any) {
  if (!Array.isArray(detail)) {
    return typeof detail === 'string' ? detail : ''
  }

  const messages = detail
    .map((item: any) => {
      const path = Array.isArray(item?.loc)
        ? item.loc.filter((part: any) => typeof part === 'string' && part !== 'body').join('.')
        : ''
      const rawMessage = String(item?.msg || '').trim()
      if (!rawMessage) return ''
      return path ? `${path}: ${rawMessage}` : rawMessage
    })
    .filter(Boolean)

  return messages.join('；')
}

function getResponseErrorMessage(data: any, fallback: string) {
  const detail = typeof data?.detail === 'string' ? data.detail.trim() : ''
  const responseMessage = typeof data?.message === 'string' ? data.message.trim() : ''
  return detail || responseMessage || fallback
}

// 创建 axios 实例
const request: AxiosInstance = axios.create({
  baseURL: API_BASE_URL,
  timeout: 30000,
  headers: {
    'Content-Type': 'application/json',
  },
})

// 请求拦截器
request.interceptors.request.use(
  (config) => {
    const token = localStorage.getItem('token')
    if (token) {
      config.headers.Authorization = `Bearer ${token}`
    }
    return config
  },
  (error) => {
    return Promise.reject(error)
  }
)

// 响应拦截器
request.interceptors.response.use(
  (response) => {
    if (String(response.config.url || '').includes('/auth/login')) {
      sessionExpiry.reset()
    }
    return response.data
  },
  (error) => {
    if (axios.isCancel(error) || error.config?.signal?.aborted) return Promise.reject(error)
    const backendServiceError = resolveBackendServiceErrorFromAxios(error)
    const suppressBackendServiceError = Boolean((error.config as any)?.suppressBackendServiceError)
    if (backendServiceError && !suppressBackendServiceError) {
      notifyBackendServiceError(backendServiceError)
      ;(error as any).__backendServiceErrorNotified = true
    }

    const isLicenseRequired = error.response?.status === 403 && error.response?.data?.code === 'LICENSE_REQUIRED'
    if (isLicenseRequired) {
      window.dispatchEvent(new CustomEvent('pcids-license-invalid'))
      return Promise.reject(error)
    }

    const isLoginApi = String(error.config?.url || '').includes('/auth/login')
    if (error.response?.status === 401 && !isLoginApi) {
      const authorization = String(error.config?.headers?.Authorization || '')
      const requestToken = /^Bearer\s+(.+)$/i.exec(authorization)?.[1] || null
      sessionExpiry.handle(
        requestToken,
        (error.config as any)?.skipAutoErrorMessage
          ? undefined
          : getResponseErrorMessage(error.response.data, '登录已过期，请重新登录'),
      )
      return Promise.reject(error)
    }

    if ((error.config as any)?.skipAutoErrorMessage) {
      return Promise.reject(error)
    }

    if (error.response) {
      const { status, data } = error.response

      if (status === 401) {
        message.error(getResponseErrorMessage(data, '请求未通过认证'))
      } else if (status === 403) {
        // 如果是登录接口，不需要在这里弹出错误，交由页面处理
        if (!isLoginApi) {
          message.error(getResponseErrorMessage(data, '无权限访问'))
        }
      } else if (status === 404) {
        message.error(getResponseErrorMessage(data, '资源不存在'))
      } else if (status === 422) {
        message.error(formatValidationErrorDetail(data?.detail) || '提交内容不符合要求')
      } else {
        // 对于服务端业务错误保留轻提示，服务异常场景统一走全局弹窗。
        if (!isLoginApi && !backendServiceError) {
          message.error(getResponseErrorMessage(data, '请求失败'))
        }
      }
    } else if (!backendServiceError) {
      message.error('网络错误，请检查后端服务是否启动')
    }
    return Promise.reject(error)
  }
)

export default request

export const licenseApi = {
  getStatus: () => request.get('/license/status', {
    skipAutoErrorMessage: true,
    suppressBackendServiceError: true,
  } as any),
  getMachineRequest: () => request.get('/license/machine-request', {
    skipAutoErrorMessage: true,
    suppressBackendServiceError: true,
  } as any),
  importLicense: (data: FormData) => request.post('/license/import', data, {
    headers: { 'Content-Type': 'multipart/form-data' },
    skipAutoErrorMessage: true,
    suppressBackendServiceError: true,
  } as any),
}

// 认证服务
export const authApi = {
  login: (username: string, password: string) => {
    const params = new URLSearchParams()
    params.append('username', username)
    params.append('password', password)
    return request.post('/auth/login', params, {
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    })
  },
  logout: () => request.post('/auth/logout'),
  getMe: () => request.get('/auth/me'),
  updateMe: (data: any) => request.put('/auth/me', data),
  updatePassword: (data: any) => request.put('/auth/password', data),
  uploadAvatar: (data: FormData) => request.post('/auth/avatar', data, {
    headers: { 'Content-Type': 'multipart/form-data' }
  }),
}

export const metaApi = {
  getIdes: () => request.get('/meta/ides', {
    skipAutoErrorMessage: true,
    suppressBackendServiceError: true,
  } as any),
  getBurners: () => request.get('/meta/burners', {
    skipAutoErrorMessage: true,
    suppressBackendServiceError: true,
  } as any),
}

// 消息服务
export const messageApi = {
  getList: (params?: { page?: number; page_size?: number; is_read?: number }) =>
    request.get('/messages', { params }),
  readAll: () => request.put('/messages/read-all'),
}

// 用户服务
export const userApi = {
  getList: (params?: { page?: number; page_size?: number; keyword?: string; role_id?: number; status?: number; sort_field?: string; sort_order?: string }) =>
    request.get('/users', { params }),
  getById: (id: number) => request.get(`/users/${id}`),
  create: (data: { username: string; password: string; display_name?: string; email?: string; role_id?: number; status?: number; remark?: string }) =>
    request.post('/users', data),
  update: (id: number, data: { display_name?: string; email?: string; role_id?: number; status?: number; remark?: string }) =>
    request.put(`/users/${id}`, data),
  checkUsername: (username: string, exclude_id?: number) =>
    request.get('/users/check-username', { params: { username, exclude_id }, skipAutoErrorMessage: true } as any),
  delete: (id: number) => request.delete(`/users/${id}`),
  resetPassword: (id: number) => request.put(`/users/${id}/reset-password`),
}

// 角色服务
export const roleApi = {
  getOptions: async () => {
    const optionsConfig = { skipAutoErrorMessage: true } as any
    try {
      return await request.get('/roles/options', optionsConfig)
    } catch (error: any) {
      const { status, data } = error?.response || {}
      // Older FastAPI servers can match "options" as an invalid numeric role_id.
      const legacyRoute = status === 422 && Array.isArray(data?.detail) && data.detail.some(
        (item: any) => item?.loc?.[0] === 'path' && item?.loc?.[1] === 'role_id',
      )
      if (status !== 404 && !legacyRoute) throw error
    }

    const roles: unknown[] = []
    const pageSize = 100
    for (let page = 1; ; page += 1) {
      const result: any = await request.get('/roles', {
        ...optionsConfig,
        params: { page, page_size: pageSize },
      })
      if (result?.code !== 0 || !Array.isArray(result.data)) return result
      roles.push(...result.data)
      if (result.data.length < pageSize || !Number.isInteger(result.total) || roles.length >= result.total) {
        return { code: 0, data: roles }
      }
    }
  },
  getList: (params?: { page?: number; page_size?: number; keyword?: string }) =>
    request.get('/roles', { params }),
  create: (data: { name: string; description?: string; status?: number; data_scope?: string; permission_ids?: number[] }) =>
    request.post('/roles', data),
  update: (id: number, data: { name?: string; description?: string; status?: number; data_scope?: string; permission_ids?: number[] }) =>
    request.put(`/roles/${id}`, data),
  delete: (id: number) => request.delete(`/roles/${id}`),
}

// 产品服务
export const productApi = {
  getList: (params?: { page?: number; page_size?: number; keyword?: string; chip_type?: string; sort_field?: string; sort_order?: string; catalog?: 'burning' | 'protocol' }) =>
    request.get('/products', { params }),
  create: (data: {
    name: string
    chip_type: string
    chip_model?: string
    serial_number?: string
    burn_interface?: string
    interface?: string
    config_description?: string
    usage_description?: string
    board_image?: string
  }) =>
    request.post('/products', data, { skipAutoErrorMessage: true } as any),
  update: (id: number, data: Record<string, any>) =>
    request.put(`/products/${id}`, data, { skipAutoErrorMessage: true } as any),
  delete: (id: number) => request.delete(`/products/${id}`),
  uploadImage: (file: File) => {
    const form = new FormData()
    form.append('file', file)
    return request.post('/products/upload-image', form, { headers: { 'Content-Type': 'multipart/form-data' }, skipAutoErrorMessage: true } as any)
  },
}

// 烧录器服务
export const burnerApi = {
  getList: (params?: { page?: number; page_size?: number; keyword?: string; status?: number; node_scope?: string; device_categories?: string; ids?: string; include_runtime_status?: boolean; sort_field?: string; sort_order?: string; catalog?: 'burning' }) =>
    request.get('/burners', { params }),
  create: (data: Record<string, any>, config?: Record<string, any>) =>
    request.post('/burners', data, config),
  update: (id: number, data: Record<string, any>, config?: Record<string, any>) =>
    request.put(`/burners/${id}`, data, config),
  delete: (id: number, config?: Record<string, any>) => request.delete(`/burners/${id}`, config),
  scan: (data?: { burner_id?: number; type?: string; location?: string; strategy?: number; allow_fallback?: boolean; agent_url?: string }) => request.post('/burners/scan', data),
  discovery: (data?: { scope?: 'local' | 'all'; editing_burner_id?: number; agent_url?: string }) =>
    request.post('/burners/discovery', data, { suppressBackendServiceError: true } as any),
}

// 脚本服务
export type ScriptBindingReviewStatus = 'clear' | 'review' | 'issues'

export type ScriptBindingReviewItem = {
  id: number
  name: string
  task_type: string
  script_source: 'system' | 'custom'
  status: ScriptBindingReviewStatus
  config_state: 'missing' | 'skipped' | 'invalid' | 'valid'
  boards: { binding: string; matched: number | null }[]
  burners: { binding: string; matched: number | null; enabled: number | null }[]
  issues: { code: string; severity: 'error' | 'warning'; field: string; message: string; binding: string | null }[]
}

export type ScriptBindingReviewResult = {
  checks: { board_catalog: boolean; burner_catalog: boolean }
  summary: Record<ScriptBindingReviewStatus, number>
  results: ScriptBindingReviewItem[]
  missing_ids: number[]
}

export const scriptApi = {
  getList: (params?: { page?: number; page_size?: number; keyword?: string; script_type?: string; script_source?: string; task_type?: string; sort_field?: string; sort_order?: string; catalog?: 'burning'; chip_type?: string; associated_burner?: string }) =>
    request.get('/scripts', { params }),
  getById: (id: number, catalog?: 'burning') => request.get(`/scripts/${id}`, { params: { catalog } }),
  create: (data: { name: string; type: string; content: string; task_type?: string }) =>
    request.post('/scripts', data),
  update: (id: number, data: Record<string, any>) =>
    request.put(`/scripts/${id}`, data),
  delete: (id: number) => request.delete(`/scripts/${id}`),
  getContent: (id: number) => request.get(`/scripts/${id}/content`),
  reviewBindings: (scriptIds: number[], signal: AbortSignal) => request.post<unknown, {
    code: number
    data?: ScriptBindingReviewResult
  }>('/scripts/binding-review', { script_ids: scriptIds }, {
    signal,
    skipAutoErrorMessage: true,
  } as AxiosRequestConfig & { skipAutoErrorMessage: boolean }),
}

// 烧录任务服务
export type TaskPlanPreview = {
  task_type: 'board' | 'os' | 'hybrid'
  transport: string
  source: 'auto' | 'local' | 'server' | 'codearts'
  availability: Record<'local' | 'server' | 'codearts', boolean>
  artifact: { name: string; version: string }
  board_name: string | null
  burner_name: string | null
  script_name: string | null
  storage_mode: string
  retain_artifact: boolean
  timeout_seconds: number
  retries: number
  blocked_count: number
  stages: { code: string; status: 'ready' | 'pending' | 'blocked' | 'skipped'; description: string }[]
}

export const taskApi = {
  getList: (params?: { page?: number; page_size?: number; status?: number; sort_field?: string; sort_order?: string; board_name?: string; keyword?: string; project_key?: string }, silent = false) =>
    request.get('/tasks', { params, ...(silent ? { skipAutoErrorMessage: true, suppressBackendServiceError: true } : {}) } as any),
  preflight: (data: Record<string, any>) => request.post('/tasks/preflight', data, {
    timeout: 15 * 60 * 1000, skipAutoErrorMessage: true, suppressBackendServiceError: true,
  } as any),
  previewPlan: (data: Record<string, unknown>, signal: AbortSignal) => request.post<unknown, {
    code: number
    data?: TaskPlanPreview
  }>('/tasks/plan-preview', data, { signal, skipAutoErrorMessage: true } as AxiosRequestConfig & { skipAutoErrorMessage: boolean }),
  create: (data: { software_name: string; repository_id?: number; task_type?: 'board' | 'os' | 'hybrid'; board_name?: string; config_json?: string; target_ip?: string; target_port?: number; product_id?: number; burner_id?: number; script_id?: number; agent_url?: string; keep_local?: number; integrity?: number; expected_checksum?: string; version_check?: number; history_checksum?: string; override_confirmed?: number; override_token?: string; auto_execute?: boolean }) =>
    request.post('/tasks', data, {
      // Web-session artifacts may require the user to finish a browser download first.
      timeout: 15 * 60 * 1000,
      skipAutoErrorMessage: true,
      suppressBackendServiceError: true,
    } as any),
  getWizardContext: () => request.get('/tasks/wizard/context'),
  getVersionBaselineStatus: (repository_id: number) => request.get('/tasks/version-baseline', { params: { repository_id } }),
  testOsConnection: (data: Record<string, any>) =>
    request.post('/tasks/os/connection-test', data, {
      timeout: 45000,
      skipAutoErrorMessage: true,
      suppressBackendServiceError: true,
    } as any),
  testHybridConnection: (data: Record<string, any>) =>
    request.post('/tasks/hybrid/connection-test', data, {
      timeout: 45000,
      skipAutoErrorMessage: true,
      suppressBackendServiceError: true,
    } as any),
  update: (id: number, data: Record<string, any>) =>
    request.put(`/tasks/${id}`, data),
  delete: (id: number) => request.delete(`/tasks/${id}`),
  getById: (id: number, silent = false) =>
    request.get(`/tasks/${id}`, silent ? { skipAutoErrorMessage: true, suppressBackendServiceError: true } as any : undefined),
  getStatus: (id: number) =>
    request.get(`/tasks/${id}/status`, { skipAutoErrorMessage: true, suppressBackendServiceError: true } as any),
  preflightExisting: (id: number) => request.post(`/tasks/${id}/preflight`, {}, {
    timeout: 15 * 60 * 1000, skipAutoErrorMessage: true, suppressBackendServiceError: true,
  } as any),
  execute: (id: number, override_token?: string) => request.post(`/tasks/${id}/execute`, { override_token }),
  terminate: (id: number, data?: { reason?: string }) => request.post(`/tasks/${id}/terminate`, data || {}),
  override: (id: number, override_token: string) => request.post(`/tasks/${id}/override`, { override_token }),
  getConsistencyReportHtml: (id: number, print = false) =>
    request.get(`/tasks/${id}/consistency/report/html`, { params: { print: print ? 1 : 0 }, responseType: 'blob' as any }),
  getConsistencyReportCsv: (id: number) =>
    request.get(`/tasks/${id}/consistency/report/csv`, { responseType: 'blob' as any }),
}

// 履历记录服务
export const recordApi = {
  getList: (params?: { page?: number; page_size?: number; keyword?: string; sort_field?: string; sort_order?: string; serial_number?: string; board_name?: string; software_name?: string; operator?: string; result?: string; type?: string; start_date?: string; end_date?: string; os_name?: string; project_key?: string }) =>
    request.get('/records', { params }),
  create: (data: Record<string, any>) =>
    request.post('/records', data),
}

// 日志服务
export const logApi = {
  getLoginLogs: (params?: { page?: number; page_size?: number; user_id?: number; start_date?: string; end_date?: string }) =>
    request.get('/logs/login', { params }),
  getOperationLogs: (params?: { page?: number; page_size?: number; module?: string; start_date?: string; end_date?: string }) =>
    request.get('/logs/operation', { params }),
  clearLoginLogs: () => request.delete('/logs/login/clear'),
  clearOperationLogs: () => request.delete('/logs/operation/clear'),
}

// 终端业务数据同步服务
export const businessSyncApi = {
  getStatus: () => request.get('/business-sync/status', {
    skipAutoErrorMessage: true,
    suppressBackendServiceError: true,
  } as any),
  trigger: () => request.post('/business-sync/trigger', undefined, {
    skipAutoErrorMessage: true,
    suppressBackendServiceError: true,
    timeout: 5 * 60 * 1000,
  } as any),
}

// 制品仓库服务
export type RepositoryDigestAlgorithm = 'sha256' | 'md5'

export type LocalArtifactVerificationResult = {
  status: 'matched' | 'mismatch' | 'unregistered'
  version: string | null
  bytes: number
  actual: Record<RepositoryDigestAlgorithm, string>
  registered: Partial<Record<RepositoryDigestAlgorithm, string>>
  matches: Partial<Record<RepositoryDigestAlgorithm, boolean>>
}

export const repositoryApi = {
  getList: (params?: { page?: number; page_size?: number; keyword?: string; _ts?: number; project_key?: string; artifact_location?: string; focus_id?: number; catalog?: 'burning' }) =>
    request.get('/repositories', { params }),
  create: (data: { name: string; repo_id?: string; tenant?: string; description?: string; version?: string; file_url?: string; size?: number; md5?: string; sha256?: string; project_key?: string }) =>
    request.post('/repositories', data),
  update: (id: number, data: Record<string, any>) =>
    request.put(`/repositories/${id}`, data),
  delete: (id: number) => request.delete(`/repositories/${id}`),
  deleteArtifact: (id: number, scope: 'local' | 'server' | 'all') =>
    request.delete(`/repositories/${id}/artifact`, { params: { scope } }),
  getById: (id: number, catalog?: 'burning') => request.get(`/repositories/${id}`, { params: { catalog } }),
  verifyLocalArtifact: (id: number, signal: AbortSignal) => request.post<unknown, {
    code: number
    data?: LocalArtifactVerificationResult
  }>(`/repositories/${id}/verify-local`, undefined, {
    signal,
    timeout: 5 * 60 * 1000,
    skipAutoErrorMessage: true,
  } as AxiosRequestConfig & { skipAutoErrorMessage: boolean }),
  uploadFile: (file: File) => {
    const form = new FormData()
    form.append('file', file)
    return request.post('/repositories/upload', form, {
      headers: { 'Content-Type': 'multipart/form-data' },
    })
  },
  getTree: (params?: { mode?: 'online' | 'offline' }) => request.get('/repositories/tree', { params }),
  getCodeartsConfig: (params?: { project_key?: string }) => request.get('/repositories/codearts/config', { params }),
  getCodeartsStatus: (params?: { project_key?: string }, signal?: AbortSignal) =>
    request.get('/repositories/codearts/status', { params, signal, skipAutoErrorMessage: true, suppressBackendServiceError: true } as any),
  getCodeartsAutoSyncStatus: (params: { project_key: string }) =>
    request.get('/repositories/codearts/auto-sync/status', { params, skipAutoErrorMessage: true, suppressBackendServiceError: true } as any),
  triggerCodeartsAutoSync: (data: { project_key: string; trigger_source?: string }) =>
    request.post('/repositories/codearts/auto-sync/trigger', data, { skipAutoErrorMessage: true, suppressBackendServiceError: true } as any),
  setCodeartsConfig: (data: Record<string, any>) => request.post('/repositories/codearts/config', data),
  rollbackNewCodeartsProject: (projectId: string) =>
    request.delete(`/repositories/codearts/config/${encodeURIComponent(projectId)}/rollback`, {
      skipAutoErrorMessage: true,
    } as any),
  syncCodeartsProject: (data: { project_id: string; full_refresh?: boolean; initial_sync?: boolean }) => request.post('/repositories/codearts/sync', data, {
    skipAutoErrorMessage: true,
    timeout: 31 * 60 * 1000,
  } as any),
  importCodeartsArtifact: (data: { project_id: string; package_id: string; version_id: string; repo_id?: string; download_uri?: string; name?: string; version?: string; description?: string }) =>
    request.post('/repositories/codearts/import', data),
  downloadCodeartsArtifactToServer: (data: { project_id: string; download_uri: string; name?: string; id?: number; target?: 'server' | 'local'; progress_id?: string }) =>
    request.post('/repositories/codearts/download/server', data, {
      skipAutoErrorMessage: true,
      timeout: (data.target === 'local' ? 31 : 36) * 60 * 1000,
    } as any),
  getDownloadProgress: (id: string, signal: AbortSignal) =>
    request.get(`/repositories/codearts/download/progress/${id}`, {
      signal, timeout: 3000, skipAutoErrorMessage: true, suppressBackendServiceError: true,
    } as any),
  downloadCodeartsArtifactToLocal: (params: { project_id: string; download_uri: string; name?: string; id?: number }) =>
    request.get('/repositories/codearts/download/local', { params, responseType: 'blob' }),
  downloadLocalRepositoryFile: (id: number) =>
    request.get(`/repositories/${id}/download`, { responseType: 'blob' }),
  listProjectMembers: (projectKey: string) => request.get(`/repositories/projects/${projectKey}/members`),
  listProjectInviteCandidates: (projectKey: string, keyword: string) =>
    request.get(`/repositories/projects/${projectKey}/invite-candidates`, { params: { keyword: keyword || undefined } }),
  inviteProjectMember: (projectKey: string, data: { username: string; role?: 'admin' | 'member' }) =>
    request.post(`/repositories/projects/${projectKey}/members`, data),
  updateProjectMemberRole: (projectKey: string, userId: number, data: { role: 'admin' | 'member' }) =>
    request.put(`/repositories/projects/${projectKey}/members/${userId}`, data),
  deleteProjectMember: (projectKey: string, userId: number) => request.delete(`/repositories/projects/${projectKey}/members/${userId}`),
  getProjectPermissions: (projectKey: string) => request.get(`/repositories/projects/${projectKey}/permissions`),
  setProjectPermissions: (projectKey: string, data: Record<string, any>) => request.put(`/repositories/projects/${projectKey}/permissions`, data),
  deleteProject: (projectKey: string) => request.delete(`/repositories/projects/${projectKey}`),
}

// 异常注入服务
export const injectionApi = {
  getList: (params?: { page?: number; page_size?: number; keyword?: string; status?: number; type?: string; injection_type?: string }) =>
    request.get('/injections', { params }),
  create: (data: { type: string; target: string; config?: string }) =>
    request.post('/injections', data),
  update: (id: number, data: Record<string, any>) =>
    request.put(`/injections/${id}`, data),
  delete: (id: number) => request.delete(`/injections/${id}`),
  getById: (id: number) => request.get(`/injections/${id}`),
  execute: (id: number) => request.post(`/injections/${id}/execute`),
  scanPowerPorts: () => request.get('/injections/power-off/scan-ports'),
  testStorageFullConnection: (data: Record<string, any>) =>
    request.post('/injections/storage-full/connection-test', data, {
      timeout: 45000,
      skipAutoErrorMessage: true,
      suppressBackendServiceError: true,
    } as any),
  testNetworkErrorConnection: (data: Record<string, any>) =>
    request.post('/injections/network-error/connection-test', data, {
      timeout: 45000,
      skipAutoErrorMessage: true,
      suppressBackendServiceError: true,
    } as any),
  testPermissionErrorConnection: (data: Record<string, any>) =>
    request.post('/injections/permission-error/connection-test', data, {
      timeout: 45000,
      skipAutoErrorMessage: true,
      suppressBackendServiceError: true,
    } as any),
  revealPassword: (id: number, signal: AbortSignal) =>
    request.post(`/injections/${id}/credentials/reveal`, undefined, { signal, skipAutoErrorMessage: true } as any),
  getRunDetail: (runId: number, signal?: AbortSignal) => request.get(`/injections/runs/${runId}`, signal
    ? { signal, skipAutoErrorMessage: true, suppressBackendServiceError: true } as any
    : undefined),
  recoverRun: (runId: number) => request.post(`/injections/runs/${runId}/recover`),
  deleteRun: (runId: number) => request.delete(`/injections/runs/${runId}`),
}

// 通信协议测试服务
export const protocolTestApi = {
  getList: (params?: { page?: number; page_size?: number; keyword?: string; result?: string }) =>
    request.get('/protocol-tests', { params }),
  create: (data: { target: string; address?: string; data?: string }) =>
    request.post('/protocol-tests', data),
  update: (id: number, data: Record<string, any>) =>
    request.put(`/protocol-tests/${id}`, data),
  delete: (id: number) => request.delete(`/protocol-tests/${id}`),
  getById: (id: number) => request.get(`/protocol-tests/${id}`),
  connect: (data: { target: string; protocol: string; config?: Record<string, any> }) =>
    request.post('/protocol-tests/connect', data),
  scanChannel: (data: { protocol: string; config?: Record<string, any> }, signal?: AbortSignal) =>
    request.post('/protocol-tests/channel/scan', data, { signal, skipAutoErrorMessage: true, suppressBackendServiceError: Boolean(signal) } as any),
  connectChannel: (data: { target: string; protocol: string; config?: Record<string, any> }) =>
    request.post('/protocol-tests/channel/connect', data),
  disconnect: (sessionId: number) =>
    request.post(`/protocol-tests/${sessionId}/disconnect`),
  send: (sessionId: number, data: { frame_id?: string; dlc?: number; data?: string; config?: Record<string, any> }) =>
    request.post(`/protocol-tests/${sessionId}/send`, data),
  getLogs: (sessionId: number, params?: { page?: number; page_size?: number; after_id?: number; include_summary?: boolean }, signal?: AbortSignal) =>
    request.get(`/protocol-tests/${sessionId}/logs`, { params, signal, ...(signal ? { skipAutoErrorMessage: true, suppressBackendServiceError: true } : {}) } as any),
  clearLogs: (sessionId: number) =>
    request.post(`/protocol-tests/${sessionId}/logs/clear`),
  getRecords: (params?: { page?: number; page_size?: number; keyword?: string; protocol?: string; executor?: string }) =>
    request.get('/protocol-tests/records', { params }),
  getRecordDetail: (recordId: number) =>
    request.get(`/protocol-tests/records/${recordId}`),
  deleteRecord: (recordId: number) =>
    request.delete(`/protocol-tests/records/${recordId}`),
  getReportPdf: (recordId: number) => request.get(`/protocol-tests/${recordId}/report/pdf`, { responseType: 'blob' }),
  getReportHtml: (recordId: number, print = false) =>
    request.get(`/protocol-tests/${recordId}/report/html`, { params: { print: print ? 1 : 0 }, responseType: 'blob' as any }),
  getReportCsv: (recordId: number) =>
    request.get(`/protocol-tests/${recordId}/report/csv`, { responseType: 'blob' as any }),
}

// 工作台服务
export const dashboardApi = {
  getStats: (params?: { trend_months?: number; target_months?: number }) => request.get('/dashboard/stats', { params }),
}
