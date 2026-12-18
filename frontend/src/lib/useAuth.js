import { useEffect, useState } from 'react'
import getSupabaseClient from './supabase'
import { API_BASE_URL } from './api'

let refreshInFlight = null
let expiryNotified = false

function notifySessionExpired() {
  if (expiryNotified) return
  expiryNotified = true
  if (typeof window !== 'undefined') window.dispatchEvent(new CustomEvent('upfeed-session-expired'))
}

async function refreshSession(client) {
  if (!refreshInFlight) {
    refreshInFlight = client.auth.refreshSession().finally(() => { refreshInFlight = null })
  }
  return refreshInFlight
}

export async function authenticatedFetch(path, options = {}, expectedUserId) {
  const client = await getSupabaseClient()
  if (!client) throw new Error('Sign-in is not configured yet.')
  const { data, error } = await client.auth.getSession()
  if (error || !data.session) {
    if (expectedUserId) {
      try { await client.auth.signOut({ scope: 'local' }) } catch { /* local session may already be gone */ }
      notifySessionExpired()
      throw new Error('Your session expired. Please sign in again.')
    }
    throw new Error('Please sign in to continue.')
  }
  const owner = data.session.user.id
  if (expectedUserId && owner !== expectedUserId) throw new Error('Your account changed. Please try again.')
  const url = `${API_BASE_URL}${path}`
  const send = token => fetch(url, {
    ...options,
    headers: { ...options.headers, Authorization: `Bearer ${token}` },
  })
  let response = await send(data.session.access_token)
  if (response.status === 401) {
    if (import.meta.env.DEV) console.warn(`API returned 401: ${path}`)
    try {
      const refreshed = await refreshSession(client)
      const session = refreshed.data?.session
      if (refreshed.error || !session || session.user.id !== owner) throw new Error('Session refresh failed')
      response = await send(session.access_token)
      if (response.status === 401) throw new Error('Refreshed session was rejected')
      expiryNotified = false
    } catch {
      try { await client.auth.signOut({ scope: 'local' }) } catch { /* local session may already be gone */ }
      notifySessionExpired()
      throw new Error('Your session expired. Please sign in again.')
    }
  }
  const current = await client.auth.getSession()
  if (current.data.session?.user.id !== owner) throw new Error('Your account changed. Please try again.')
  return response
}

export default function useAuth() {
  const [state, setState] = useState({ session: null, loading: true, configured: true })
  useEffect(() => {
    let active = true
    let subscription
    getSupabaseClient().then(client => {
      if (!active) return
      if (!client) { setState({ session: null, loading: false, configured: false }); return }
      // INITIAL_SESSION also fires after restoring a session from storage.
      subscription = client.auth.onAuthStateChange((_event, session) => {
        if (active) setState({ session, loading: false, configured: true })
      }).data.subscription
    }).catch(() => { if (active) setState({ session: null, loading: false, configured: false }) })
    return () => { active = false; subscription?.unsubscribe() }
  }, [])
  return { ...state, user: state.session?.user || null }
}

export async function accountRequest(path, options = {}) {
  const { expectedUserId, ...requestOptions } = options
  const response = await authenticatedFetch(path, {
    ...requestOptions,
    headers: { 'Content-Type': 'application/json', ...requestOptions.headers },
  }, expectedUserId)
  const result = await response.json()
  if (!response.ok || result.status !== 'success') {
    const message = typeof result.detail === 'string' ? result.detail : result.message
    throw new Error(message || 'Could not save your changes. Please try again.')
  }
  return result.data
}
