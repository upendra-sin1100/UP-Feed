const RENDER_API_URL = 'https://upfeed.onrender.com'

function resolveApiBaseUrl(value) {
  if (!value) return RENDER_API_URL
  try {
    const url = new URL(value)
    const isRenderHost = url.hostname === 'onrender.com' || url.hostname.endsWith('.onrender.com')
    if (url.protocol !== 'https:' || !isRenderHost
      || ['localhost', '127.0.0.1', '::1'].includes(url.hostname)) {
      return RENDER_API_URL
    }
    return url.toString().replace(/\/+$/, '')
  } catch {
    return RENDER_API_URL
  }
}

export const API_BASE_URL = resolveApiBaseUrl(import.meta.env.VITE_API_URL)
