import { speak, stopSpeech } from './lib/speech'
import { useState, useEffect, useRef, useCallback } from 'react'
import './App.css'
import './edition.css'
import useFeed from './lib/useFeed'
import useAuth, { accountRequest, authenticatedFetch } from './lib/useAuth'
import getSupabaseClient from './lib/supabase'
import { API_BASE_URL as API } from './lib/api'
import { Capacitor } from '@capacitor/core'
import { PushNotifications } from '@capacitor/push-notifications'
import { App as CapacitorApp } from '@capacitor/app'
import { Browser } from '@capacitor/browser'
import { StatusBar } from '@capacitor/status-bar'
import AuthModal from './AuthModal'
import { Search, Sun, Moon, RefreshCw, ArrowUpRight, Bookmark, Newspaper, Bell, BellRing, Settings, LogOut, LogIn, Share2, Check, Trash2, Heart } from 'lucide-react'

const REFRESH_INTERVAL = 3 * 60 * 1000 // Poll for fresh stories every 3 minutes

// ── Primary tabs (always visible) ────────────────────────────────────────────
const PRIMARY_TABS = [
  { slug: 'technology', label: 'Tech' },
  { slug: 'world', label: 'World' },
  { slug: 'india', label: '🇮🇳 India' },
  { slug: 'science', label: 'Science' },
]

// ── Dropdown "More" categories ────────────────────────────────────────────────
const MORE_TABS = [
  { slug: 'business', label: '💼 Business' },
  { slug: 'stock-market', label: '📈 Stock Market' },
  { slug: 'health', label: '🩺 Health' },
  { slug: 'sports', label: '⚽ Sports' },
  { slug: 'entertainment', label: '🎬 Entertainment' },
  { slug: 'politics', label: '🏛️ Politics' },
  { slug: 'gaming', label: '🎮 Gaming' },
  { slug: 'environment', label: '🌿 Environment' },
  { slug: 'cryptocurrency', label: '₿ Crypto' },
  { slug: 'automobile', label: '🚗 Automobile' },
]

const ALL_TABS = [...PRIMARY_TABS, ...MORE_TABS]
const INTEREST_OPTIONS = [
  { value: 'technology', label: 'AI/Tech' },
  { value: 'entertainment', label: 'Movies' },
  { value: 'gaming', label: 'Games' },
  { value: 'trending', label: 'Trending' },
  { value: 'world', label: 'World' },
  { value: 'science', label: 'Science' },
  { value: 'business', label: 'Business' },
  { value: 'health', label: 'Health' },
  { value: 'sports', label: 'Sports' },
  { value: 'politics', label: 'Politics' },
  { value: 'india', label: 'India' },
  { value: 'stock-market', label: 'Stock Market' },
  { value: 'environment', label: 'Environment' },
  { value: 'cryptocurrency', label: 'Cryptocurrency' },
  { value: 'automobile', label: 'Automobile' },
]
const EMPTY_PREFERENCES = {
  interests: [],
  allow_unverified_push: false,
  onboarding_complete: false,
}

function decodeVapidPublicKey(value) {
  const padding = '='.repeat((4 - value.length % 4) % 4)
  const base64 = (value + padding).replace(/-/g, '+').replace(/_/g, '/')
  const raw = window.atob(base64)
  return Uint8Array.from(raw, character => character.charCodeAt(0))
}

function isAppleMobile() {
  return typeof navigator !== 'undefined' && (/iPhone|iPad|iPod/.test(navigator.userAgent)
    || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1))
}

function pushUnsupportedMessage() {
  return isAppleMobile()
    ? 'Add to Home Screen first, then enable here.'
    : 'Notifications are not supported by this browser or page context.'
}

// ── Toast ─────────────────────────────────────────────────────────────────────
let _toastId = 0
function useToasts() {
  const [toasts, setToasts] = useState([])
  const recent = useRef(new Map())
  const add = useCallback((message, type = 'info', duration = 3500) => {
    const key = `${type}:${message}`
    if (recent.current.has(key)) return
    const id = ++_toastId
    recent.current.set(key, id)
    setToasts(p => [...p, { id, message, type }])
    setTimeout(() => {
      recent.current.delete(key)
      setToasts(p => p.filter(t => t.id !== id))
    }, duration)
  }, [])
  const remove = useCallback(id => setToasts(p => p.filter(t => t.id !== id)), [])
  return { toasts, addToast: add, removeToast: remove }
}

// ── Hindi Translation via Google Translate (free endpoint) ────────────────────
async function translateToHindi(text) {
  if (!text) return null
  try {
    // Split text into chunks to avoid URI Too Long (414) errors
    const MAX_LENGTH = 1200
    const chunks = []
    let current = ''
    const parts = text.split(/(?<=[.!?\n])\s+/)

    for (const part of parts) {
      if ((current + part).length > MAX_LENGTH && current.length > 0) {
        chunks.push(current)
        current = part + ' '
      } else {
        current += part + ' '
      }
    }
    if (current.trim()) chunks.push(current)

    let fullTranslation = ''
    for (const chunk of chunks) {
      if (!chunk.trim()) continue
      const url = `https://translate.googleapis.com/translate_a/single?client=gtx&sl=en&tl=hi&dt=t&q=${encodeURIComponent(chunk.trim())}`
      const res = await fetch(url)
      const data = await res.json()
      if (data && data[0]) {
        fullTranslation += data[0].map(c => c[0]).join('') + ' '
      }
    }
    return fullTranslation.trim() || null
  } catch (e) {
    console.error('Translation error:', e)
    return null
  }
}

// ── Share ─────────────────────────────────────────────────────────────────────
async function shareArticle(title, url, addToast) {
  if (navigator.share) {
    try { await navigator.share({ title, url }); return } catch (e) { if (e.name === 'AbortError') return }
  }
  navigator.clipboard.writeText(url)
    .then(() => addToast('Link copied!', 'success'))
    .catch(() => addToast('Could not copy link.', 'error'))
}

// ── Collection Modal ──────────────────────────────────────────────────────────
function CollectionModal({ collections, onSelect, onCreateNew, onClose }) {
  const dialogRef = useRef(null)
  useEffect(() => {
    const previous = document.activeElement
    dialogRef.current?.querySelector('button')?.focus()
    return () => previous?.focus()
  }, [])
  const [newName, setNewName] = useState('')
  const [creating, setCreating] = useState(false)
  const [mode, setMode] = useState('choice')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const save = async id => {
    if (saving) return
    setSaving(true); setError('')
    try { await onSelect(id); onClose() }
    catch (err) { setError(err.message || 'Could not save. Please try again.') }
    finally { setSaving(false) }
  }

  const createAndReset = async name => {
    setCreating(true)
    try {
      await onCreateNew(name)
      setNewName('')
    } catch (err) { setError(err.message || 'Could not create collection.') } finally {
      setCreating(false)
    }
  }

  return (
    <div className="overlay overlay--save" onClick={() => !saving && !creating && onClose()}>
      <div className="collection-modal" ref={dialogRef} role="dialog" aria-modal="true" aria-label="Save article" onClick={e => e.stopPropagation()}
        onKeyDown={e => {
          if (e.key === 'Escape' && !saving && !creating) onClose()
          if (e.key === 'Tab') {
            const controls = [...dialogRef.current.querySelectorAll('button:not(:disabled), input:not(:disabled)')]
            const first = controls[0], last = controls.at(-1)
            if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last?.focus() }
            if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first?.focus() }
          }
        }}>
        <div className="collection-modal__header">
          <span>Save article</span>
          <button className="close-x" onClick={() => !saving && !creating && onClose()}>✕</button>
        </div>
        {error && <p className="auth-error" role="alert">{error}</p>}
        {saving && <p role="status">Saving story…</p>}
        {mode === 'choice' ? (
          <div className="save-choice">
            <button className="save-choice-card save-choice-card--accent" disabled={saving || creating} onClick={() => save(null)}>
              <span className="save-choice-card__title">Save as is</span>
              <span className="save-choice-card__desc">Store it in your general saved list.</span>
            </button>
            <button className="save-choice-card" onClick={() => setMode('collection')}>
              <span className="save-choice-card__title">Make a collection</span>
              <span className="save-choice-card__desc">Pick an existing collection or create a new one.</span>
            </button>
          </div>
        ) : (
          <>
            <div className="collection-toolbar">
              <button className="collection-back-btn" onClick={() => setMode('choice')}>← Back</button>
              <span>Save to a collection</span>
            </div>
            <div className="collection-list">
              {collections.map(c => (
                <button key={c.id} className="collection-item" disabled={saving || creating} onClick={() => save(c.id)}>
                  <span className="col-dot" style={{ background: c.color || 'var(--accent)' }} />
                  {c.name}
                </button>
              ))}
            </div>
            <div className="collection-new">
              <input className="collection-input" placeholder="New collection name…"
                value={newName} onChange={e => setNewName(e.target.value)}
                onKeyDown={e => { if (e.key === 'Enter' && newName.trim()) createAndReset(newName.trim()) }}
              />
              <button className="collection-create-btn" disabled={!newName.trim() || creating || saving}
                onClick={() => { if (newName.trim()) createAndReset(newName.trim()) }}>
                {creating ? '…' : '+ Create'}
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  )
}

function PreferencesModal({ preferences, isOnboarding, onSave, onClose, onEnablePush, onDisablePush, pushStatus, pushMessage, pushEnabling }) {
  const dialogRef = useRef(null)
  const [selected, setSelected] = useState(preferences.interests || [])
  const [allowUnverified, setAllowUnverified] = useState(Boolean(preferences.allow_unverified_push))
  const [step, setStep] = useState(1)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    const previous = document.activeElement
    dialogRef.current?.querySelector('button')?.focus()
    return () => previous?.focus()
  }, [])

  const toggleInterest = interest => {
    setSelected(current => current.includes(interest)
      ? current.filter(value => value !== interest)
      : [...current, interest])
  }
  const save = async (interests, onboardingComplete = true) => {
    if (saving || (isOnboarding && step === 1 && interests.length === 0)) return
    setSaving(true)
    setError('')
    try {
      await onSave({ interests, allow_unverified_push: allowUnverified, onboarding_complete: onboardingComplete })
      if (isOnboarding && !onboardingComplete) setStep(2)
    } catch (saveError) {
      setError(saveError.message || 'Could not save your preferences.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="overlay overlay--save" onClick={() => !saving && onClose()}>
      <section
        className={`collection-modal preferences-modal ${isOnboarding ? 'preferences-modal--onboarding' : ''}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby="preferences-title"
        ref={dialogRef}
        onClick={event => event.stopPropagation()}
        onKeyDown={event => {
          if (event.key === 'Escape' && !saving) onClose()
          if (event.key === 'Tab') {
            const controls = [...dialogRef.current.querySelectorAll('button:not(:disabled), input:not(:disabled)')]
            const first = controls[0], last = controls.at(-1)
            if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus() }
            if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus() }
          }
        }}
      >
        <div className="collection-modal__header">
          <span id="preferences-title">{isOnboarding ? (step === 1 ? 'Pick your interests' : 'Get alerts') : 'Settings'}</span>
          <button type="button" className="close-x" aria-label="Close preferences" onClick={() => !saving && onClose()}>✕</button>
        </div>
        <div className="preferences-modal__content">
          {(!isOnboarding || step === 1) ? <>
          {!isOnboarding && <h2 className="settings-section-title">My interests</h2>}
          <p className="preferences-modal__intro">Choose at least one topic. Other categories will still appear in your feed.</p>
          <div className="interest-options" aria-label="Choose your interests">
            {INTEREST_OPTIONS.map(option => (
              <button
                type="button"
                key={option.value}
                className={`interest-option ${selected.includes(option.value) ? 'interest-option--selected' : ''}`}
                aria-pressed={selected.includes(option.value)}
                disabled={saving}
                onClick={() => toggleInterest(option.value)}
              >
                {option.label}
              </button>
            ))}
          </div>
          {!isOnboarding && <label className="unverified-interest">
            <input
              type="checkbox"
              checked={allowUnverified}
              disabled={saving}
              onChange={event => setAllowUnverified(event.target.checked)}
            />
            <span>Allow push notifications for unverified articles</span>
          </label>}
          {!isOnboarding && <div className="settings-notifications">
            <div><h3>Notifications</h3><p className="notification-status">Status: <strong>{pushStatus}</strong></p>
              {pushMessage && <p className="push-message" role="status">{pushMessage}</p>}</div>
            <button type="button" className={`notification-toggle ${pushStatus === 'On' ? 'is-on' : ''}`} role="switch" aria-checked={pushStatus === 'On'} disabled={pushEnabling} onClick={pushStatus === 'On' ? onDisablePush : onEnablePush}>{pushStatus === 'On' ? 'Turn off' : 'Turn on'}</button>
          </div>}
          {error && <p className="auth-error" role="alert">{error}</p>}
          <div className="preferences-modal__actions">
            <button type="button" className="auth-submit" disabled={saving || (isOnboarding && selected.length === 0)} onClick={() => save(selected, !isOnboarding)}>
              {saving ? 'Saving…' : isOnboarding ? 'Continue' : 'Save preferences'}
            </button>
          </div>
          </> : <div className="onboarding-alerts">
            <p className="preferences-modal__intro">Get a quiet heads-up when important stories match your interests, so you can catch up without checking your feed.</p>
            <div className="notification-status" role="status">Notifications: <strong>{pushStatus}</strong></div>
            {pushMessage && <p className="push-message" role="status">{pushMessage}</p>}
            {error && <p className="auth-error" role="alert">{error}</p>}
            <div className="preferences-modal__actions">
              <button type="button" className="auth-switch" disabled={saving || pushEnabling} onClick={() => save(selected, true)}>Maybe later</button>
              <button type="button" className="auth-submit" disabled={saving || pushEnabling} onClick={async () => {
                const enabled = await onEnablePush()
                if (enabled) await save(selected, true)
              }}>{pushEnabling ? 'Enabling…' : 'Enable notifications'}</button>
            </div>
          </div>}
        </div>
      </section>
    </div>
  )
}

// ── Main App ──────────────────────────────────────────────────────────────────
export default function App() {
  const { user, session, loading: authLoading, configured } = useAuth()
  const [showWelcome, setShowWelcome] = useState(() => new URLSearchParams(window.location.search).get('welcome') === '1')
  useEffect(() => {
    if (!showWelcome || !user) return
    const url = new URL(window.location.href)
    url.searchParams.delete('welcome')
    window.history.replaceState(window.history.state, '', `${url.pathname}${url.search}${url.hash}`)
  }, [showWelcome, user])
  const [authOpen, setAuthOpen] = useState(false)
  const [preferencesOpen, setPreferencesOpen] = useState(false)
  const [pushEnabling, setPushEnabling] = useState(false)
  const [pushStatus, setPushStatus] = useState('Off')
  const [pushMessage, setPushMessage] = useState('')
  const nativeDeviceToken = useRef(null)
  const [preferencesState, setPreferencesState] = useState({ userId: null, data: EMPTY_PREFERENCES, loaded: false })
  const [pendingSave, setPendingSave] = useState(null)
  const [library, setLibrary] = useState({ userId: null, collections: [], bookmarks: [] })
  const collections = user && library.userId === user.id ? library.collections : []
  const savedBookmarks = user && library.userId === user.id ? library.bookmarks : []
  const savedUrls = new Set(savedBookmarks.map(a => a.url))
  const [activeTab, setActiveTab] = useState('technology')
  const [activeColl, setActiveColl] = useState(null)
  const [busyIds, setBusyIds] = useState([])
  const [readerData, setReaderData] = useState(null)
  const [readerArticle, setReaderArticle] = useState(null)
  const [readerImageFailed, setReaderImageFailed] = useState(false)
  const [verdictDetailsOpen, setVerdictDetailsOpen] = useState(false)
  const [readerHindi, setReaderHindi] = useState(null)
  const [readerTranslating, setReaderTranslating] = useState(false)
  const [isReading, setIsReading] = useState(false)
  const [readerUrl, setReaderUrl] = useState(null)
  const [isSpeaking, setIsSpeaking] = useState(false)
  const [speakLang, setSpeakLang] = useState('en')      // 'en' | 'hi'
  const [darkMode, setDarkMode] = useState(() => {
    try {
      const saved = localStorage.getItem('upfeed-theme')
      if (saved === 'light' || saved === 'dark') return saved === 'dark'
      if (typeof window !== 'undefined' && window.matchMedia) {
        return window.matchMedia('(prefers-color-scheme: dark)').matches
      }
    } catch {
      // Ignore storage/matchMedia errors
    }
    return document.documentElement.getAttribute('data-theme') === 'dark'
  })
  const [searchQuery, setSearchQuery] = useState('')
  const [committedQuery, setCommittedQuery] = useState('')
  const searchActive = Boolean(committedQuery)
  const setSearchActive = () => setCommittedQuery('')
  const [freshScope, setFreshScope] = useState(null)
  const [collPickerFor, setCollPickerFor] = useState(null)
  const [sortMode, setSortMode] = useState('latest')
  const [verifiedOnly, setVerifiedOnly] = useState(false)
  const [factchecksByUrl, setFactchecksByUrl] = useState({})
  const [moreOpen, setMoreOpen] = useState(false)
  const [moreMenuStyle, setMoreMenuStyle] = useState(null)
  const [headerCompact, setHeaderCompact] = useState(false)
  const [installPrompt, setInstallPrompt] = useState(null)
  const [installHelpOpen, setInstallHelpOpen] = useState(false)
  const [isStandaloneApp, setIsStandaloneApp] = useState(() =>
    typeof window !== 'undefined' && (
      window.matchMedia?.('(display-mode: standalone)').matches || window.navigator.standalone === true
    ),
  )
  const [isMobileViewport, setIsMobileViewport] = useState(() =>
    typeof window !== 'undefined' && window.matchMedia('(max-width: 700px)').matches,
  )
  const [isInstallBannerDismissed, setIsInstallBannerDismissed] = useState(() => {
    try { return window.sessionStorage.getItem('upfeed-install-dismissed') === '1' }
    catch { return false }
  })
  const isAppleMobile = typeof navigator !== 'undefined'
    && (/iPad|iPhone|iPod/i.test(navigator.userAgent)
      || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1))

  // Translation states per-article: { [articleId]: { loading, text } }
  const [translations, setTranslations] = useState({})

  const { toasts, addToast, removeToast } = useToasts()
  const moreRef = useRef(null)
  const moreButtonRef = useRef(null)
  const refreshTimer = useRef(null)
  const sentinelRef = useRef(null)   // infinite scroll sentinel
  const readerRequest = useRef(0)

  useEffect(() => {
    if (Capacitor.isNativePlatform()) return undefined

    const viewport = window.matchMedia('(max-width: 700px)')
    const updateViewport = event => setIsMobileViewport(event.matches)
    const handleInstallPrompt = event => {
      event.preventDefault()
      setInstallPrompt(event)
    }
    const handleInstalled = () => setIsStandaloneApp(true)
    viewport.addEventListener?.('change', updateViewport)
    window.addEventListener('beforeinstallprompt', handleInstallPrompt)
    window.addEventListener('appinstalled', handleInstalled)
    return () => {
      viewport.removeEventListener?.('change', updateViewport)
      window.removeEventListener('beforeinstallprompt', handleInstallPrompt)
      window.removeEventListener('appinstalled', handleInstalled)
    }
  }, [])

  const dismissInstallBanner = () => {
    setIsInstallBannerDismissed(true)
    try { window.sessionStorage.setItem('upfeed-install-dismissed', '1') }
    catch { /* The banner can still be dismissed if storage is unavailable. */ }
  }

  const promptToInstall = async () => {
    if (!installPrompt) {
      setInstallHelpOpen(open => !open)
      return
    }
    try {
      await installPrompt.prompt()
      const choice = await installPrompt.userChoice
      setInstallPrompt(null)
      if (choice?.outcome === 'accepted') dismissInstallBanner()
    } catch {
      setInstallHelpOpen(true)
    }
  }

  useEffect(() => {
    const onExpired = () => {
      setAuthOpen(true)
      addToast('Your session expired. Please sign in again.', 'error', 6000)
    }
    window.addEventListener('upfeed-session-expired', onExpired)
    return () => window.removeEventListener('upfeed-session-expired', onExpired)
  }, [addToast])

  const isSavedView = activeTab === 'saved'
  const activeTabLabel = ALL_TABS.find(t => t.slug === activeTab)?.label || activeTab
  const userId = user?.id
  const pushSupported = typeof window !== 'undefined'
    && (Capacitor.isNativePlatform() || (window.isSecureContext
      && typeof Notification !== 'undefined'
      && typeof PushManager !== 'undefined'
      && 'serviceWorker' in navigator))
  const preferencesLoaded = !userId || (preferencesState.userId === userId && preferencesState.loaded)
  const userPreferences = userId && preferencesState.userId === userId
    ? preferencesState.data
    : EMPTY_PREFERENCES

  useEffect(() => {
    let active = true
    if (!userId) return () => { active = false }
    accountRequest('/api/preferences', { expectedUserId: userId })
      .then(data => {
        if (!active) return
        const next = {
          interests: Array.isArray(data.interests) ? data.interests : [],
          allow_unverified_push: Boolean(data.allow_unverified_push),
          onboarding_complete: Boolean(data.onboarding_complete),
        }
        setPreferencesState({ userId, data: next, loaded: true })
        setPreferencesOpen(!next.onboarding_complete && !next.interests.length)
      })
      .catch(error => {
        if (!active) return
        setPreferencesState({ userId, data: EMPTY_PREFERENCES, loaded: true })
        setPreferencesOpen(false)
        console.warn('Could not load user preferences:', error)
        addToast(error.message || 'Could not load your preferences.', 'error')
      })
    return () => { active = false }
  }, [userId, addToast])

  useEffect(() => {
    let active = true
    const readStatus = async () => {
      if (!userId) { setPushStatus('Off'); return }
      if (Capacitor.isNativePlatform()) return
      if (typeof Notification === 'undefined' || !('serviceWorker' in navigator) || typeof PushManager === 'undefined') {
        setPushStatus('Off')
        return
      }
      if (Notification.permission === 'denied') { setPushStatus('Blocked'); return }
      try {
        const registration = await navigator.serviceWorker.getRegistration()
        const subscription = await registration?.pushManager?.getSubscription()
        if (active) setPushStatus(subscription ? 'On' : 'Off')
      } catch {
        if (active) setPushStatus('Off')
      }
    }
    readStatus()
    return () => { active = false }
  }, [userId])

  useEffect(() => {
    let active = true
    if (!userId || !Capacitor.isNativePlatform()) return () => { active = false }
    PushNotifications.checkPermissions()
      .then(permission => {
        if (!active) return
        if (permission.receive === 'denied') { setPushStatus('Blocked'); return }
        return accountRequest('/api/fcm-devices', { expectedUserId: userId })
          .then(data => { if (active) setPushStatus(data.enabled ? 'On' : 'Off') })
      })
      .catch(() => { if (active) setPushStatus('Off') })
    return () => { active = false }
  }, [userId])

  useEffect(() => {
    if (!Capacitor.isNativePlatform()) return
    StatusBar.hide().catch(() => {})
  }, [])

  // ── Theme sync (system default on first load, persist user toggle) ──
  useEffect(() => {
    document.documentElement.setAttribute('data-theme', darkMode ? 'dark' : 'light')
  }, [darkMode])

  useEffect(() => {
    if (typeof window === 'undefined' || !window.matchMedia) return
    const media = window.matchMedia('(prefers-color-scheme: dark)')
    const onChange = event => {
      try {
        const saved = localStorage.getItem('upfeed-theme')
        if (saved !== 'light' && saved !== 'dark') {
          setDarkMode(event.matches)
        }
      } catch {
        setDarkMode(event.matches)
      }
    }
    media.addEventListener?.('change', onChange)
    return () => media.removeEventListener?.('change', onChange)
  }, [])

  const toggleTheme = () => {
    setDarkMode(current => {
      const next = !current
      try {
        localStorage.setItem('upfeed-theme', next ? 'dark' : 'light')
      } catch {
        // Ignore storage errors
      }
      return next
    })
  }

  // ── Close more dropdown on outside click ──
  useEffect(() => {
    const handler = e => { if (moreRef.current && !moreRef.current.contains(e.target)) setMoreOpen(false) }
    document.addEventListener('mousedown', handler)
    return () => document.removeEventListener('mousedown', handler)
  }, [])

  useEffect(() => {
    const onScroll = () => setHeaderCompact(window.scrollY > 24)
    window.addEventListener('scroll', onScroll, { passive: true })
    onScroll()
    return () => window.removeEventListener('scroll', onScroll)
  }, [])

  useEffect(() => {
    if (!moreOpen || !moreButtonRef.current) return
    const rect = moreButtonRef.current.getBoundingClientRect()
    setMoreMenuStyle({
      top: rect.bottom + 8,
      left: Math.min(rect.left, window.innerWidth - 232),
      minWidth: rect.width,
    })
  }, [moreOpen, activeTab])

  const feedPath = searchActive
    ? `/api/search?q=${encodeURIComponent(committedQuery)}&limit=20`
    : isSavedView ? `/api/bookmarks${activeColl !== null ? `?collection_id=${activeColl}` : ''}`
      : `/api/news/${activeTab}?sort=${sortMode}&limit=20`
  const { articles: displayArticles, loading, loadingMore, hasMore, error: feedError,
    updatedAt, fromCache, refresh, loadMore } = useFeed(feedPath, isSavedView && !searchActive ? session?.access_token : null, !isSavedView || searchActive || Boolean(user), userId)
  const displayArticlesRef = useRef(displayArticles)
  useEffect(() => {
    displayArticlesRef.current = displayArticles
  }, [displayArticles])
  useEffect(() => {
    const controller = new AbortController()
    const loadFactchecks = async () => {
      try {
        const response = session?.access_token
          ? await authenticatedFetch('/articles?page=1&limit=100', {
          signal: controller.signal,
          }, userId)
          : await fetch(`${API}/articles?page=1&limit=100`, { signal: controller.signal })
        const result = await response.json()
        if (!response.ok || result.status !== 'success') {
          throw new Error(result.detail || 'Could not load fact-checks.')
        }
        const byUrl = {}
        for (const article of result.data || []) {
          if (!article.url || !['verified', 'reported', 'unverified', 'disputed'].includes(article.verdict)) continue
          byUrl[article.url] = {
            verdict: article.verdict,
            confidence: article.confidence,
            reasons: Array.isArray(article.reasons) ? article.reasons : [],
            sources: Array.isArray(article.sources) ? article.sources : [],
          }
        }
        if (!controller.signal.aborted) setFactchecksByUrl(byUrl)
      } catch (error) {
        if (!controller.signal.aborted) console.warn('Could not load article verdicts:', error)
      }
    }
    loadFactchecks()
    return () => controller.abort()
  }, [session?.access_token, userId])
  const freshAvailable = freshScope === feedPath && !isSavedView && !searchActive
  const fetchNews = () => { setFreshScope(null); return refresh() }
  const saveUserPreferences = async next => {
    const saved = await accountRequest('/api/preferences', {
      method: 'PUT',
      expectedUserId: userId,
      body: JSON.stringify({ ...next, onboarding_complete: Boolean(next.onboarding_complete) }),
    })
    setPreferencesState({ userId, data: saved, loaded: true })
    if (saved.onboarding_complete) {
      setPreferencesOpen(false)
      addToast('Your preferences are saved.', 'success')
    }
  }
  const enablePushNotifications = async () => {
    if (Capacitor.isNativePlatform()) {
      setPushMessage('')
      setPushEnabling(true)
      let registrationListener
      let errorListener
      let timeoutId
      try {
        let permission = await PushNotifications.checkPermissions()
        if (permission.receive !== 'granted') permission = await PushNotifications.requestPermissions()
        if (permission.receive !== 'granted') {
          setPushStatus(permission.receive === 'denied' ? 'Blocked' : 'Off')
          setPushMessage(permission.receive === 'denied'
            ? 'Notifications are blocked. Allow them in Android Settings → Apps → UpFeed → Notifications.'
            : 'Notification permission was not granted. You can try again anytime.')
          return false
        }
        const registered = new Promise(resolve => {
          registrationListener = PushNotifications.addListener('registration', async token => {
            try {
              await accountRequest('/api/fcm-devices', {
                method: 'POST', expectedUserId: userId,
                body: JSON.stringify({ token: token.value, platform: 'android' }),
              })
              nativeDeviceToken.current = token.value
              setPushStatus('On')
              setPushMessage('Notifications are enabled on this device.')
              resolve(true)
            } catch (error) {
              setPushMessage(error.message || 'Could not save this device registration.')
              resolve(false)
            }
          })
          errorListener = PushNotifications.addListener('registrationError', error => {
            setPushMessage(error?.error || 'Android could not register this device for notifications.')
            resolve(false)
          })
        })
        await PushNotifications.register()
        const timeout = new Promise(resolve => {
          timeoutId = window.setTimeout(() => {
            setPushMessage('Android did not return a device token. Check Firebase setup and try again.')
            resolve(false)
          }, 15000)
        })
        return await Promise.race([registered, timeout])
      } catch (error) {
        setPushMessage(error.message || 'Could not enable Android notifications.')
        return false
      } finally {
        clearTimeout(timeoutId)
        registrationListener?.then(listener => listener.remove())
        errorListener?.then(listener => listener.remove())
        setPushEnabling(false)
      }
    }
    const publicKey = import.meta.env.VITE_VAPID_PUBLIC_KEY
    if (!pushSupported) {
      setPushMessage(pushUnsupportedMessage())
      return false
    }
    if (!publicKey) {
      setPushMessage('Notifications are not configured: VITE_VAPID_PUBLIC_KEY is missing.')
      return false
    }
    setPushMessage('')
    // Keep the permission request directly in the user click handler.
    const permissionRequest = Notification.requestPermission()
    setPushEnabling(true)
    try {
      const permission = await permissionRequest
      if (permission === 'denied') {
        setPushStatus('Blocked')
        setPushMessage('Notifications are blocked. Allow them in your browser’s site settings, then try again.')
        return false
      }
      if (permission !== 'granted') {
        setPushStatus('Off')
        setPushMessage('Notification permission was not granted. You can try again anytime.')
        return false
      }
      const registration = await navigator.serviceWorker.register('/service-worker.js')
      const existing = await registration.pushManager.getSubscription()
      const subscription = existing || await registration.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: decodeVapidPublicKey(publicKey),
      })
      const keys = subscription.toJSON().keys
      if (!keys?.p256dh || !keys.auth) throw new Error('The browser returned an incomplete push subscription.')
      await accountRequest('/api/push-subscriptions', {
        method: 'POST',
        expectedUserId: userId,
        body: JSON.stringify({ endpoint: subscription.endpoint, keys }),
      })
      setPushStatus('On')
      setPushMessage('Notifications are enabled.')
      return true
    } catch (error) {
      setPushMessage(error.message || 'Could not enable notifications.')
      return false
    } finally {
      setPushEnabling(false)
    }
  }
  const disablePushNotifications = async () => {
    setPushEnabling(true)
    setPushMessage('')
    try {
      if (Capacitor.isNativePlatform()) {
        await accountRequest('/api/fcm-devices', { method: 'DELETE', expectedUserId: userId })
        nativeDeviceToken.current = null
        setPushStatus('Off')
        setPushMessage('Notifications are off for this account on this device.')
        return
      }
      const registration = await navigator.serviceWorker.getRegistration()
      const subscription = await registration?.pushManager?.getSubscription()
      if (subscription) {
        const keys = subscription.toJSON().keys
        await accountRequest('/api/push-subscriptions', {
          method: 'DELETE', expectedUserId: userId,
          body: JSON.stringify({ endpoint: subscription.endpoint, keys }),
        })
        await subscription.unsubscribe()
      }
      setPushStatus(typeof Notification !== 'undefined' && Notification.permission === 'denied' ? 'Blocked' : 'Off')
      setPushMessage('Notifications are off.')
    } catch (error) {
      setPushMessage(error.message || 'Could not turn off notifications.')
    } finally { setPushEnabling(false) }
  }
  const runSearch = q => {
    if (!q.trim()) return
    setCommittedQuery(q.trim())
    setMoreOpen(false)
    if (q.trim() === committedQuery) refresh()
  }

  useEffect(() => {
    const sentinel = sentinelRef.current
    if (!sentinel || loading || loadingMore || feedError || !hasMore) return
    const observer = new IntersectionObserver(entries => {
      if (entries[0].isIntersecting) loadMore()
    }, { rootMargin: '400px' })
    observer.observe(sentinel)
    return () => observer.disconnect()
  }, [loadMore, loading, loadingMore, feedError, hasMore])

  useEffect(() => {
    if (isSavedView || searchActive) return
    const checkForNewStories = async () => {
      if (document.visibilityState === 'hidden' || loading) return
      const current = displayArticlesRef.current
      if (!current.length) return
      try {
        const res = await fetch(`${API}/api/news/${activeTab}?sort=${sortMode}&limit=10&refresh=true`)
        const data = await res.json()
        if (!res.ok || data.status !== 'success' || !Array.isArray(data.data)) return
        const existingKeys = new Set(current.map(a => a.url || a.id))
        const hasNew = data.data.some(a => {
          const key = a.url || a.id
          return key && !existingKeys.has(key)
        })
        if (hasNew) setFreshScope(feedPath)
      } catch {
        // Ignore transient polling failures
      }
    }
    refreshTimer.current = setInterval(checkForNewStories, REFRESH_INTERVAL)
    return () => clearInterval(refreshTimer.current)
  }, [activeTab, sortMode, isSavedView, searchActive, loading, feedPath])

  // Library data belongs to a specific account and never survives an account switch.
  useEffect(() => {
    if (!user) return
    const controller = new AbortController()
    const owner = user.id
    const options = { signal: controller.signal, expectedUserId: owner }
    const loadBookmarks = async () => {
      const items = []
      for (let page = 1; ; page++) {
        const batch = await accountRequest(`/api/bookmarks?page=${page}&limit=100`, options)
        items.push(...batch)
        if (batch.length < 100) return items
      }
    }
    Promise.all([accountRequest('/api/collections', options), loadBookmarks()])
      .then(([items, bookmarks]) => {
        if (!controller.signal.aborted) setLibrary({ userId: owner, collections: items, bookmarks })
      }).catch(err => { if (!controller.signal.aborted) addToast(err.message, 'error') })
    return () => controller.abort()
  }, [user, addToast])

  const requestSave = article => {
    if (!user) { setPendingSave(article); setAuthOpen(true); return }
    setCollPickerFor(article)
  }
  const signOut = async () => {
    try {
      if (Capacitor.isNativePlatform() && userId) {
        try { await accountRequest('/api/fcm-devices', { method: 'DELETE', expectedUserId: userId }) }
        catch { addToast('Could not remove this device’s notification registration.', 'error') }
      }
      const client = await getSupabaseClient()
      const { error } = await client.auth.signOut({ scope: 'local' })
      if (error) throw error
      setAuthOpen(false)
      setLibrary({ userId: null, collections: [], bookmarks: [] })
      setCollPickerFor(null); setPendingSave(null); setActiveColl(null)
      addToast('Signed out.', 'info')
    } catch (err) { addToast(err.message || 'Could not sign out.', 'error') }
  }

  // ── Hindi Translation handler ──
  const handleTranslate = useCallback(async (articleId, text) => {
    setTranslations(prev => ({ ...prev, [articleId]: { loading: true, text: null } }))
    const translated = await translateToHindi(text)
    if (translated) {
      setTranslations(prev => ({ ...prev, [articleId]: { loading: false, text: translated } }))
    } else {
      setTranslations(prev => { const n = { ...prev }; delete n[articleId]; return n })
      addToast('Translation failed. Try again.', 'error')
    }
  }, [addToast])

  const clearTranslation = useCallback(articleId => {
    setTranslations(prev => { const n = { ...prev }; delete n[articleId]; return n })
  }, [])

  // ── Bookmark helpers ──
  const setBusy = (id, v) => setBusyIds(cur => v ? [...cur, id] : cur.filter(x => x !== id))

  const saveBookmark = async (article, collectionId = null) => {
    if (!user) throw new Error('Please sign in to save this story.')
    const key = article.id || article.url
    setBusy(key, true)
    try {
      const saved = await accountRequest('/api/bookmarks', {
        expectedUserId: user.id,
        method: 'POST',
        body: JSON.stringify({
          title: article.title,
          url: article.url,
          image_url: article.image_url || null,
          ai_summary: article.ai_summary ?? null,
          description: article.description || null,
          source: article.source || null,
          published_at: article.published_at || null,
          collection_id: collectionId,
          verdict: article.factcheck?.verdict ?? article.verdict ?? null,
        }),
      })
      setLibrary(prev => ({ userId: user.id,
        collections: prev.userId === user.id ? prev.collections : [],
        bookmarks: [...(prev.userId === user.id ? prev.bookmarks : []).filter(a => a.url !== saved.url), saved] }))
      addToast('Story saved to your reading room.', 'success')
      if (isSavedView) refresh()
    } finally { setBusy(key, false) }
  }

  const removeBookmark = async id => {
    setBusy(id, true)
    try {
      await accountRequest(`/api/bookmarks/${id}`, { method: 'DELETE', expectedUserId: user.id })
      // Deletion shifts offset-based pages; restart before loading another page.
      refresh()
      setLibrary(prev => ({ ...prev, bookmarks: prev.bookmarks.filter(a => a.id !== id) }))
      addToast('Story removed.', 'info')
    } catch (err) { addToast(err.message || 'Could not remove story.', 'error') }
    finally { setBusy(id, false) }
  }

  const createCollection = async name => {
    const item = await accountRequest('/api/collections', { method: 'POST', expectedUserId: user.id, body: JSON.stringify({ name, color: '#c4451e' }) })
    setLibrary(prev => ({ userId: user.id, bookmarks: prev.userId === user.id ? prev.bookmarks : [],
      collections: [...(prev.userId === user.id ? prev.collections : []).filter(c => c.id !== item.id), item] }))
    addToast(`“${name}” is ready. Select it to save your story.`, 'success')
  }

  const removeCollection = async collection => {
    if (!user || !window.confirm(`Delete “${collection.name}”? Its stories will stay in All saved stories.`)) return
    const key = `collection-${collection.id}`
    setBusy(key, true)
    try {
      await accountRequest(`/api/collections/${collection.id}`, { method: 'DELETE', expectedUserId: user.id })
      setLibrary(prev => ({ ...prev,
        collections: prev.collections.filter(c => c.id !== collection.id),
        bookmarks: prev.bookmarks.map(a => a.collection_id === collection.id ? { ...a, collection_id: null } : a),
      }))
      if (activeColl === collection.id) setActiveColl(null)
      else refresh()
      addToast('Collection deleted. Your saved stories are still in All.', 'info')
    } catch (err) { addToast(err.message || 'Could not delete collection.', 'error') }
    finally { setBusy(key, false) }
  }

  // ── Reader ──
  const handleRead = useCallback(async article => {
    const url = article.url
    setReaderArticle(article)
    setReaderImageFailed(false)
    setVerdictDetailsOpen(false)
    const fallback = { title: article.title, full_text: article.description || '', image_url: article.image_url, content_status: 'preview', message: 'This publisher could not be loaded here. Open the original article to continue reading.' }
    const requestId = ++readerRequest.current
    setIsReading(true); setReaderData(null); setReaderHindi(null); setReaderTranslating(false); setReaderUrl(url); setIsSpeaking(false); setSpeakLang('en'); stopSpeech()
    try {
      const res = await fetch(`${API}/api/read`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ url }) })
      const data = await res.json()
      if (requestId !== readerRequest.current) return
      if (data.status === 'success') {
        const fetched = data.data || {}
        const resolvedFullText = fetched.content_status === 'full'
          ? fetched.full_text
          : ((article.description && article.description.length > (fetched.full_text || '').length)
              ? article.description
              : (fetched.full_text || article.description || ''))
        setReaderData({
          ...fallback,
          ...fetched,
          title: fetched.title || article.title,
          image_url: fetched.image_url || article.image_url || null,
          full_text: resolvedFullText,
        })
        setReaderUrl(fetched.url || url)
      } else {
        setReaderData({ ...fallback, message: data.message || fallback.message })
      }
    } catch {
      if (requestId !== readerRequest.current) return
      setReaderData(fallback)
    }
  }, [])

  const closeReader = () => { ++readerRequest.current; setIsReading(false); setReaderArticle(null); setReaderUrl(null); setReaderData(null); setVerdictDetailsOpen(false); stopSpeech(); setIsSpeaking(false); setReaderHindi(null); }

  const handleReadRef = useRef(handleRead)
  useEffect(() => { handleReadRef.current = handleRead }, [handleRead])

  useEffect(() => {
    if (!Capacitor.isNativePlatform()) return
    let receivedListener
    let actionListener
    PushNotifications.addListener('pushNotificationReceived', notification => {
      if (notification.body) addToast(notification.body, 'info')
    }).then(listener => { receivedListener = listener })
    PushNotifications.addListener('pushNotificationActionPerformed', event => {
      const url = event.notification.data?.url
      if (typeof url !== 'string' || !/^https:\/\//i.test(url)) return
      const existing = displayArticlesRef.current.find(article => article.url === url)
      handleReadRef.current(existing || {
        url,
        title: event.notification.title || 'UpFeed story',
        description: event.notification.body || '',
      })
    }).then(listener => { actionListener = listener })
    return () => {
      receivedListener?.remove()
      actionListener?.remove()
    }
  }, [addToast])

  useEffect(() => {
    if (!Capacitor.isNativePlatform()) return
    let listener
    let callbackListener
    CapacitorApp.addListener('appUrlOpen', async ({ url }) => {
      if (typeof url !== 'string' || !url.startsWith('com.upendra.upfeed://login-callback')) return
      try {
        const callback = new URL(url)
        const client = await getSupabaseClient()
        if (!client) throw new Error('Sign-in is not configured yet.')
        const code = callback.searchParams.get('code')
        const tokenHash = callback.searchParams.get('token_hash')
        const type = callback.searchParams.get('type')
        const result = code
          ? await client.auth.exchangeCodeForSession(code)
          : tokenHash && type ? await client.auth.verifyOtp({ token_hash: tokenHash, type }) : null
        if (result?.error) throw result.error
        if (!result?.data?.session) throw new Error('The sign-in link could not be completed. Please try again.')
        setAuthOpen(false)
        if (callback.searchParams.has('welcome')) setShowWelcome(true)
      } catch (error) {
        addToast(error.message || 'Could not finish sign-in.', 'error')
      } finally {
        await Browser.close().catch(() => {})
      }
    }).then(handle => { callbackListener = handle })
    CapacitorApp.addListener('backButton', ({ canGoBack }) => {
      if (readerUrl || isReading) closeReader()
      else if (authOpen) { setAuthOpen(false); setPendingSave(null) }
      else if (preferencesOpen) setPreferencesOpen(false)
      else if (collPickerFor) setCollPickerFor(null)
      else if (pendingSave) setPendingSave(null)
      else if (moreOpen) setMoreOpen(false)
      else if (canGoBack && window.history.length > 1) window.history.back()
      else CapacitorApp.exitApp()
    }).then(handle => { listener = handle })
    return () => { listener?.remove(); callbackListener?.remove() }
  }, [readerUrl, isReading, authOpen, preferencesOpen, collPickerFor, pendingSave, moreOpen, addToast])

  const handleTranslateReader = async () => {
    if (readerHindi) {
      setReaderHindi(null) // Toggle back to English
      return
    }
    setReaderTranslating(true)
    const title = await translateToHindi(readerData.title)
    const summary = readerData.ai_summary ? await translateToHindi(readerData.ai_summary) : null
    const full = await translateToHindi(readerData.full_text)

    if (title || full) {
      setReaderHindi({ title: title || readerData.title, ai_summary: summary, full_text: full || readerData.full_text })
    } else {
      addToast('Translation failed.', 'error')
    }
    setReaderTranslating(false)
  }

  // TTS with language support
  const toggleSpeech = async (lang = 'en') => {
    if (isSpeaking && speakLang === lang) {
      stopSpeech(); setIsSpeaking(false); return
    }
    if (!readerData) return
    stopSpeech()

    // Speak the AI summary if available. Fallback to first part of text so it doesn't try to read forever.
    let textToSpeak = readerData.ai_summary
      ? `${readerData.title}. Summary: ${readerData.ai_summary}`
      : `${readerData.title}. ${readerData.full_text?.slice(0, 1000) || ''}`

    if (lang === 'hi') {
      if (readerHindi) {
        textToSpeak = readerHindi.ai_summary ? `${readerHindi.title}. ${readerHindi.ai_summary}` : `${readerHindi.title}. ${readerHindi.full_text?.slice(0, 1000) || ''}`
      } else {
        addToast('Translating to Hindi for speech…', 'info', 2000)
        const hindiText = await translateToHindi(textToSpeak)
        if (!hindiText) { addToast('Translation failed.', 'error'); return }
        textToSpeak = hindiText
      }
    }

    setSpeakLang(lang)
    setIsSpeaking(true)
    speak(textToSpeak, lang, () => setIsSpeaking(false))
  }

  const articlesWithFactchecks = displayArticles.map(article => ({
    ...article,
    factcheck: factchecksByUrl[article.url] || (
      article.verdict
        ? {
            verdict: article.verdict,
            confidence: article.confidence ?? null,
            reasons: Array.isArray(article.reasons) ? article.reasons : [],
            sources: Array.isArray(article.sources) ? article.sources : [],
          }
        : undefined
    ),
  }))
  const applyVerifiedFilter = verifiedOnly && !isSavedView && !searchActive
  const filteredArticles = applyVerifiedFilter
    ? articlesWithFactchecks.filter(article => article.factcheck?.verdict === 'verified')
    : articlesWithFactchecks
  const [featured, ...rest] = filteredArticles
  const readerFactcheck = readerArticle
    ? factchecksByUrl[readerArticle.url] || readerArticle.factcheck
    : null

  const switchTab = slug => {
    setActiveTab(slug)
    setSearchActive(false)
    setSearchQuery('')
    setMoreOpen(false)
    setTranslations({})
  }

  const showLoadMore = hasMore

  return (
    <div className="app-container">
      {/* Toasts */}
      <div className="toast-stack" aria-live="polite">
        {toasts.map(t => (
          <div key={t.id} className={`toast toast--${t.type}`} onClick={() => removeToast(t.id)}>{t.message}</div>
        ))}
      </div>

      {user && preferencesLoaded && preferencesOpen && (
        <PreferencesModal
          preferences={userPreferences}
          isOnboarding={!userPreferences.onboarding_complete && !userPreferences.interests.length}
          onSave={saveUserPreferences}
          onClose={() => setPreferencesOpen(false)}
          onEnablePush={enablePushNotifications}
          onDisablePush={disablePushNotifications}
          pushStatus={pushStatus}
          pushMessage={pushMessage}
          pushEnabling={pushEnabling}
        />
      )}
      {authOpen && !user && <AuthModal configured={configured}
        onClose={() => { setAuthOpen(false); setPendingSave(null) }}
        onSuccess={() => setAuthOpen(false)} />}
      {/* Header */}
      <header className={`site-header ${headerCompact ? 'site-header--compact' : ''}`}>
        <div className="header-top">
          <div className="header-logo">
            <span className="logo-mark">UP</span>
            <div className="logo-text">
              <span className="logo-title">UpFeed</span>
              <span className="logo-sub">A little perspective. Every day.</span>
            </div>
          </div>
          <div className="header-controls">
            <div className="search-wrap">
              <input aria-label="Search stories" className="search-input" placeholder="Search stories…"
                value={searchQuery}
                onChange={e => setSearchQuery(e.target.value)}
                onKeyDown={e => {
                  if (e.key === 'Enter') runSearch(searchQuery)
                  if (e.key === 'Escape') { setSearchQuery(''); setSearchActive(false) }
                }}
              />
              {searchQuery && <button aria-label="Clear search" className="search-clear" onClick={() => { setSearchQuery(''); setSearchActive(false) }}>×</button>}
              <button className="search-icon" aria-label="Submit search" onClick={() => runSearch(searchQuery)}><Search size={17} /></button>
            </div>
            <div className="header-action-group">
              {user ? (
                <div className="account-controls">
                  <span className="account-email" title={user.email}>{user.email}</span>
                  <button
                    type="button"
                    className={`header-icon-btn ${pushStatus === 'On' ? 'is-active' : ''}`}
                    disabled={!preferencesLoaded || pushEnabling}
                    aria-pressed={pushStatus === 'On'}
                    aria-label={pushEnabling ? 'Updating notifications' : pushStatus === 'On' ? 'Notifications on (click to turn off)' : 'Enable notifications'}
                    title={pushEnabling ? 'Updating…' : pushStatus === 'On' ? 'Notifications on' : 'Enable notifications'}
                    onClick={pushStatus === 'On' ? disablePushNotifications : enablePushNotifications}
                  >
                    {pushStatus === 'On' ? <BellRing size={17} /> : <Bell size={17} />}
                    {pushStatus === 'On' && <span className="header-icon-dot" aria-hidden="true" />}
                  </button>
                  <button
                    type="button"
                    className="header-icon-btn"
                    disabled={!preferencesLoaded}
                    aria-label="Settings"
                    title="Settings"
                    onClick={() => setPreferencesOpen(true)}
                  >
                    <Settings size={17} />
                  </button>
                  <button
                    type="button"
                    className="header-icon-btn"
                    aria-label="Sign out"
                    title={user.email ? `Sign out (${user.email})` : 'Sign out'}
                    onClick={signOut}
                  >
                    <LogOut size={17} />
                  </button>
                </div>
              ) : (
                <button type="button" className="account-button" disabled={authLoading} onClick={() => setAuthOpen(true)}>
                  <LogIn size={15} aria-hidden="true" />
                  <span>{authLoading ? 'Loading…' : 'Sign in'}</span>
                </button>
              )}
              <button aria-label={darkMode ? "Switch to light theme" : "Switch to dark theme"} title={darkMode ? "Switch to light theme" : "Switch to dark theme"} className="theme-toggle header-icon-btn" onClick={toggleTheme}>
                {darkMode ? <Sun size={17} /> : <Moon size={17} />}
              </button>
            </div>
          </div>
        </div>

        <nav className="genre-tabs">
          <div className="genre-tabs__categories">
            {PRIMARY_TABS.map(t => (
              <button key={t.slug} className={`tab-btn ${activeTab === t.slug && !searchActive ? 'active' : ''}`}
                onClick={() => switchTab(t.slug)}>{t.label}</button>
            ))}

            {/* More dropdown */}
            <div className="more-dropdown" ref={moreRef}>
              <button
                ref={moreButtonRef}
                className={`tab-btn more-btn ${MORE_TABS.some(t => t.slug === activeTab) && !searchActive ? 'active' : ''}`}
                onClick={() => setMoreOpen(o => !o)}
              >
                <span className="more-btn__label">More</span>
                <span className="more-btn__value">{MORE_TABS.some(t => t.slug === activeTab) ? activeTabLabel : 'Select'}</span>
                <span className="more-btn__caret">▾</span>
              </button>
              {moreOpen && (
                <div className="more-menu" style={moreMenuStyle || undefined}>
                  {MORE_TABS.map(t => (
                    <button key={t.slug} className={`more-item ${activeTab === t.slug ? 'active' : ''}`}
                      onClick={() => switchTab(t.slug)}>{t.label}</button>
                  ))}
                </div>
              )}
            </div>

            <div className="tab-divider" />

            {/* Saved */}
            <button className={`tab-btn tab-saved ${isSavedView && !searchActive ? 'active' : ''}`}
              onClick={() => switchTab('saved')}><Bookmark size={14} /> Saved</button>
          </div>

          {/* Sort pills */}
          {!isSavedView && !searchActive && (
            <>
              <div className="tab-divider tab-divider--sort" />
              <div className="sort-pills">
                {['latest', 'hot', 'trending', 'top'].map(s => (
                  <button key={s} className={`sort-pill ${sortMode === s ? 'active' : ''}`}
                    onClick={() => setSortMode(s)}>
                    {s === 'latest' ? 'Latest' : s === 'hot' ? 'Popular' : s === 'trending' ? 'Trending' : 'Top'}
                  </button>
                ))}
                <button
                  className={`sort-pill ${verifiedOnly ? 'active' : ''}`}
                  aria-pressed={verifiedOnly}
                  onClick={() => setVerifiedOnly(value => !value)}
                >
                  Verified only
                </button>
              </div>
            </>
          )}

          {/* Collection filter tabs in saved view */}
          {isSavedView && (
            <>
              <div className="tab-divider tab-divider--sort" />
              <div className="coll-tabs">
                <button className={`coll-tab ${activeColl === null ? 'active' : ''}`} onClick={() => setActiveColl(null)}>All</button>
                {collections.map(c => (
                  <span key={c.id} className="collection-tab-group">
                  <button className={`coll-tab ${activeColl === c.id ? 'active' : ''}`}
                    onClick={() => setActiveColl(c.id)}
                    style={activeColl === c.id ? { borderColor: c.color, color: c.color } : {}}>
                    <span className="col-dot" style={{ background: c.color }} />{c.name}
                  </button>
                  <button className="coll-tab collection-delete" aria-label={`Delete collection ${c.name}`}
                    title={`Delete collection ${c.name}`} disabled={busyIds.includes(`collection-${c.id}`)}
                    onClick={() => removeCollection(c)}>{busyIds.includes(`collection-${c.id}`) ? '…' : '×'}</button>
                  </span>
                ))}
              </div>
            </>
          )}
        </nav>
      </header>

      {!Capacitor.isNativePlatform() && isMobileViewport && !isStandaloneApp && !isInstallBannerDismissed && (
        <aside className="install-banner" aria-label="Install UpFeed">
          <div className="install-banner__copy">
            <strong>Take UpFeed with you</strong>
            <p>Install for a quicker, full-screen reading experience.</p>
            {installHelpOpen && (
              <p className="install-banner__help" role="status">
                {isAppleMobile
                  ? 'Tap Share, then choose “Add to Home Screen”.'
                  : 'Open your browser menu and choose “Install app” or “Add to Home screen”.'}
              </p>
            )}
          </div>
          <div className="install-banner__actions">
            <button type="button" className="install-banner__button" onClick={promptToInstall}>
              {installPrompt ? 'Install app' : 'How to install'}
            </button>
            <button type="button" className="install-banner__dismiss" aria-label="Dismiss install suggestion" onClick={dismissInstallBanner}>×</button>
          </div>
        </aside>
      )}

      {showWelcome && user && <section className="welcome-banner" role="status">
        <span className="welcome-check" aria-hidden="true">✓</span>
        <div><strong>Welcome to your reading room.</strong><p>You’re signed in. Discover a story and save something worth coming back to.</p></div>
        <button onClick={() => setShowWelcome(false)}>Start reading <span aria-hidden="true">→</span></button>
      </section>}
      <section className="edition-heading">
        <div>
          <div className="edition-kicker"><span /> THE DAILY PERSPECTIVE <span className="edition-date">{new Intl.DateTimeFormat('en', { month: 'short', day: 'numeric', year: 'numeric' }).format(new Date())}</span></div>
          <h1>{searchActive ? 'Follow your curiosity.' : isSavedView ? 'Your reading room.' : 'A world worth reading.'}</h1>
          <p>{searchActive ? `Stories matching “${committedQuery}”` : isSavedView ? 'Good stories, saved for a quieter moment.' : 'Fresh headlines, thoughtful summaries, and the stories that matter to you.'}</p>
        </div>
        <div className="edition-status">
          <button className="refresh-button" disabled={loading} onClick={() => fetchNews()}><RefreshCw size={15} className={loading ? 'spin' : ''} />{freshAvailable ? 'Check latest stories' : 'Refresh feed'}</button>
          {updatedAt && <span>{fromCache ? 'Edition checked' : 'Updated'} {new Date(updatedAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</span>}
        </div>
      </section>
      <div className="feed-section-label"><span>{searchActive ? 'Search results' : isSavedView ? 'Saved stories' : `${activeTabLabel} / ${sortMode === 'latest' ? 'The latest' : sortMode}`}</span><span>{displayArticles.length ? `${displayArticles.length} stories loaded` : 'YOUR NEXT GOOD READ'}</span></div>
      {freshAvailable && !isSavedView && !searchActive && (
        <div className="new-stories-wrap">
          <button
            type="button"
            className="new-stories-pill"
            onClick={() => { fetchNews(); window.scrollTo({ top: 0, behavior: 'smooth' }) }}
          >
            ↑ New stories
          </button>
        </div>
      )}
      {feedError && <div className="feed-error" role="alert"><span>{feedError}</span><button onClick={() => displayArticles.length && hasMore ? loadMore() : fetchNews()}>Try again</button><button onClick={() => fetchNews()}>Start fresh</button></div>}
      {/* Body */}
      {isSavedView && !searchActive && !user ? (
        <section className="saved-signin"><Bookmark size={32} /><h2>Your stories, all in one place.</h2><p>Sign in to save news and build your own collections.</p><button className="auth-submit" disabled={authLoading} onClick={() => setAuthOpen(true)}>Sign in to view saved stories</button></section>
      ) : loading ? (
        <div className="loader-container" role="status">
          <div className="loader-bar" />
          <p className="loader-text">{searchActive ? 'Searching…' : 'Fetching latest stories…'}</p>
        </div>
      ) : filteredArticles.length === 0 ? (
        <div className="empty-state">
          {applyVerifiedFilter && displayArticles.length
            ? <>
                <p>No verified stories in this batch. Load more or turn off Verified only.</p>
                {hasMore && <button className="load-more-button" onClick={loadMore}>Load more stories</button>}
              </>
            : searchActive ? <p>No results for "<strong>{searchQuery}</strong>"</p> : isSavedView ? (
              <div className="saved-empty">
                <Bookmark size={32} />
                <h2>{activeColl !== null ? 'No stories in this collection yet.' : 'No saved stories yet.'}</h2>
                <p>{activeColl !== null ? 'Save a story to this collection or view all your saved stories.' : 'Your reading list starts here. Save a story to find it here later.'}</p>
                {activeColl !== null ? (
                  <button type="button" className="load-more-button" onClick={() => setActiveColl(null)}>View all saved stories</button>
                ) : (
                  <button type="button" className="load-more-button" onClick={() => switchTab('technology')}>Explore stories</button>
                )}
              </div>
            ) : <p>No stories found. Try another topic or refresh the feed.</p>}
        </div>
      ) : (
        <main className="feed">
          {featured && (
            <ArticleCard article={featured} hero isSavedView={isSavedView} busyIds={busyIds}
              translation={translations[featured.id || featured.url]}
              onRead={handleRead} onSave={requestSave} savedUrls={savedUrls} onRemove={removeBookmark}
              onShare={a => shareArticle(a.title, a.url, addToast)}
              onTranslate={handleTranslate} onClearTranslation={clearTranslation} />
          )}
          {rest.length > 0 && (
            <div className="news-grid">
              {rest.map(article => (
                <ArticleCard key={article.id || article.url} article={article}
                  isSavedView={isSavedView} busyIds={busyIds}
                  translation={translations[article.id || article.url]}
                  onRead={handleRead} onSave={requestSave} savedUrls={savedUrls} onRemove={removeBookmark}
                  onShare={a => shareArticle(a.title, a.url, addToast)}
                  onTranslate={handleTranslate} onClearTranslation={clearTranslation} />
              ))}
            </div>
          )}

          {showLoadMore && !loadingMore && <button className="load-more-button" onClick={loadMore}>Load more stories <ArrowUpRight size={16} /></button>}
          {/* Infinite scroll sentinel */}
          <div ref={sentinelRef} className="scroll-sentinel" />

          {/* Load more spinner */}
          {loadingMore && (
            <div className="load-more-spinner">
              <div className="loading-spinner" />
              <span>Loading more stories…</span>
            </div>
          )}

          {/* End of feed */}
          {!showLoadMore && !loadingMore && displayArticles.length > 0 && (
            <div className="end-of-feed">You’ve reached the end of this edition. Check back for more.</div>
          )}
        </main>
      )}

      <footer className="site-footer"><span><strong>UpFeed</strong> / Stay curious.</span><span>Read a little. Understand more.</span><button onClick={() => window.scrollTo({ top: 0, behavior: 'smooth' })}>Back to top ↑</button></footer>
      <nav className="mobile-tab-bar" aria-label="Main navigation">
        <button type="button" className={!isSavedView ? 'active' : ''} aria-current={!isSavedView ? 'page' : undefined} onClick={() => switchTab('technology')}><Newspaper size={19} strokeWidth={1.9} /><span>Feed</span></button>
        <button type="button" className={isSavedView ? 'active' : ''} aria-current={isSavedView ? 'page' : undefined} onClick={() => switchTab('saved')}><Bookmark size={19} strokeWidth={1.9} /><span>Saved</span></button>
        <button type="button" onClick={() => { if (!user) setAuthOpen(true); else setPreferencesOpen(true) }}><Heart size={19} strokeWidth={1.9} /><span>Interests</span></button>
        <button type="button" onClick={() => { if (!user) setAuthOpen(true); else setPreferencesOpen(true) }}><Settings size={19} strokeWidth={1.9} /><span>Settings</span></button>
      </nav>
      {/* Collection picker */}
      {user && (collPickerFor || pendingSave) && (
        <CollectionModal collections={collections}
          onSelect={id => saveBookmark(collPickerFor || pendingSave, id)}
          onCreateNew={createCollection}
          onClose={() => { setCollPickerFor(null); setPendingSave(null) }} />
      )}

      {/* Reader modal */}
      {isReading && (
        <div className="overlay" inert={authOpen || Boolean(user && (collPickerFor || pendingSave))} onClick={closeReader}>
          <div className="modal" role="dialog" aria-modal="true" aria-label="Article reader" onClick={e => e.stopPropagation()}>
            <button className="modal__close close-x" onClick={closeReader}>✕</button>
            {!readerData ? (
              <div className="modal-loading"><div className="loading-spinner" /><p>Extracting & summarising…</p></div>
            ) : (
              <div className="modal-body">
                <div className="modal-header">
                  <div className="modal-top-bar">
                    <span className="modal-label">Article reader</span>
                    <a className="reader-original" href={readerUrl} target="_blank" rel="noopener noreferrer">Open original article <ArrowUpRight size={16} /></a>
                  </div>
                  {readerData.content_status === 'preview' && <p className="reader-notice" role="status">{readerData.message}</p>}
                  <div className="reader-image-wrap">
                    {readerData.image_url && !readerImageFailed ? (
                      <img className="reader-image" src={readerData.image_url} alt="" loading="lazy" referrerPolicy="no-referrer" onError={() => setReaderImageFailed(true)} />
                    ) : (
                      <div className="story-placeholder">
                        <Newspaper size={48} strokeWidth={1} />
                        <span>{readerArticle?.source || 'The daily perspective'}</span>
                        <small>UPFEED / THE READING ROOM</small>
                      </div>
                    )}
                  </div>
                  <h2 className={`modal-title ${readerHindi ? 'card__title--hindi' : ''}`}>{readerHindi ? readerHindi.title : readerData.title}</h2>
                  {readerFactcheck && (
                    <div className="reader-verdict">
                      <VerdictBadge
                        verdict={readerFactcheck.verdict}
                        onClick={() => setVerdictDetailsOpen(open => !open)}
                        expanded={verdictDetailsOpen}
                      />
                    </div>
                  )}
                  {readerFactcheck && verdictDetailsOpen && (
                    <section className="verdict-details" aria-label="Why this verdict">
                      <h3>Why this verdict</h3>
                      {readerFactcheck.confidence != null && (
                        <p className="verdict-confidence">
                          Confidence: {Math.round(readerFactcheck.confidence * 100)}%
                        </p>
                      )}
                      {readerFactcheck.reasons.length > 0
                        ? <ul>{readerFactcheck.reasons.map((reason, index) => <li key={`${index}-${reason}`}>{reason}</li>)}</ul>
                        : <p>Evidence details are not available.</p>}
                      {readerFactcheck.sources.some(isHttpUrl) && (
                        <ul className="verdict-sources">
                          {readerFactcheck.sources.filter(isHttpUrl).map(source => (
                            <li key={source}>
                              <a href={source} target="_blank" rel="noopener noreferrer">{new URL(source).hostname}</a>
                            </li>
                          ))}
                        </ul>
                      )}
                    </section>
                  )}
                  <div className="modal-actions">
                    {/* English TTS */}
                    <button
                      className={`tts-btn ${isSpeaking && speakLang === 'en' ? 'tts-btn--active' : ''}`}
                      onClick={() => toggleSpeech('en')}
                      title="Listen to summary in English"
                    >
                      {isSpeaking && speakLang === 'en' ? '⏹ Stop' : '▶ Listen'}
                    </button>
                    {/* Hindi TTS */}
                    <button
                      className={`tts-btn tts-btn--hindi ${isSpeaking && speakLang === 'hi' ? 'tts-btn--active' : ''}`}
                      onClick={() => toggleSpeech('hi')}
                      title="Listen to summary in Hindi"
                    >
                      {isSpeaking && speakLang === 'hi' ? '⏹ रुकें' : '▶ हिंदी'}
                    </button>
                    {/* Translate Text Button */}
                    <button
                      className={`tts-btn ${readerHindi ? 'tts-btn--active' : ''}`}
                      onClick={handleTranslateReader}
                      disabled={readerTranslating}
                      title="Translate article text to Hindi"
                    >
                      {readerTranslating ? 'अ Translating...' : (readerHindi ? 'A Show English' : 'अ Translate Text')}
                    </button>

                    <button className="share-btn-modal" onClick={() => shareArticle(readerData.title, readerUrl, addToast)}>↗ Share</button>
                    <button className="save-btn-modal" onClick={() => requestSave({
                      title: readerData.title,
                      url: readerUrl,
                      image_url: readerData.image_url || readerArticle?.image_url || null,
                      source: readerArticle?.source || null,
                      description: readerArticle?.description || readerData.full_text || null,
                      published_at: readerArticle?.published_at || null,
                      verdict: readerFactcheck?.verdict || readerArticle?.verdict || null,
                      ai_summary: readerData.ai_summary || null,
                    })}>⊙ Save</button>
                  </div>
                </div>
                {(readerHindi ? readerHindi.ai_summary : readerData.ai_summary) && (
                  <div className="modal-summary">
                    <div className="summary-header"><span className="summary-icon">✦</span><span className="summary-title">{readerHindi ? 'सारांश (Summary)' : 'Quick summary'}</span></div>
                    <p className={readerHindi ? 'card__title--hindi' : ''}>{readerHindi ? readerHindi.ai_summary : readerData.ai_summary}</p>
                  </div>
                )}
                <div className="modal-divider" />
                <div className="modal-full-text">
                  <h4 className="full-text-label">{readerHindi ? 'पूरा लेख' : readerData.content_status === 'preview' ? 'Article preview' : 'Article text'}</h4>
                  <p className={readerHindi ? 'card__title--hindi' : ''}>{readerHindi ? readerHindi.full_text : readerData.full_text}</p>
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}

// ── Article Card ──────────────────────────────────────────────────────────────
function ArticleCard({ article, hero, isSavedView, busyIds, savedUrls, translation, onRead, onSave, onRemove, onShare, onTranslate, onClearTranslation }) {
  const key = article.id || article.url
  const isBusy = busyIds.includes(key)
  const isBookmarked = savedUrls?.has(article.url)
  const [failedImage, setFailedImage] = useState(null)
  const [previewImage, setPreviewImage] = useState(null)
  const imageRef = useRef(null)
  const directImage = article.image_url
  const imageUrl = previewImage?.url === article.url ? previewImage.image : directImage
  const imageFailed = !imageUrl || failedImage === imageUrl
  useEffect(() => {
    if (directImage && failedImage !== directImage) return
    const controller = new AbortController()
    const element = imageRef.current
    if (!element) return
    const observer = new IntersectionObserver(entries => {
      if (!entries[0].isIntersecting) return
      observer.disconnect()
      fetch(`${API}/api/article-preview?url=${encodeURIComponent(article.url)}`, { signal: controller.signal })
        .then(r => r.json()).then(data => {
          if (!controller.signal.aborted) setPreviewImage({ url: article.url, image: data.data?.image_url })
        }).catch(() => {})
    }, { rootMargin: '100px' })
    observer.observe(element)
    return () => { controller.abort(); observer.disconnect() }
  }, [article.url, directImage, failedImage])
  const published = article.published_at && !Number.isNaN(Date.parse(article.published_at)) ? new Date(article.published_at) : null

  const isTranslated = translation && translation.text
  const isTranslating = translation && translation.loading

  const handleTranslateClick = e => {
    e.stopPropagation()
    if (isTranslated) {
      onClearTranslation(key)
    } else {
      onTranslate(key, `${article.title}. ${article.description || ''}`)
    }
  }

  const displayTitle = isTranslated ? translation.text.split('.')[0] : article.title
  const displayDesc = isTranslated
    ? translation.text.split('.').slice(1).join('.').trim()
    : article.description

  if (hero) {
    return (
      <article className="card card--hero" onClick={() => onRead(article)}>
        <div ref={imageRef} className="card__img-wrap card__img-wrap--hero">
          {!imageFailed ? <img referrerPolicy="no-referrer" src={imageUrl} alt="" loading="lazy" onError={() => setFailedImage(imageUrl)} /> : <div className="story-placeholder"><Newspaper size={hero ? 68 : 40} strokeWidth={1} /><span>{article.source || 'The daily perspective'}</span><small>UPFEED / THE READING ROOM</small></div>}
          <div className="card__img-fade" />
        </div>
        <div className="card__body card__body--hero">
          <div className="card__label-row">
            <span className="card__label">In focus</span>
            <VerdictBadge verdict={article.factcheck?.verdict} />
          </div>
          <h2 className={`card__title card__title--hero ${isTranslated ? 'card__title--hindi' : ''}`}>{displayTitle}</h2>
          {displayDesc && <p className="card__desc">{displayDesc}</p>}
          <div className="story-meta"><span className="card__source">{article.source || 'Saved story'}</span>{published && <time dateTime={published.toISOString()} title={published.toLocaleString()}>{published.toLocaleDateString([], { month: 'short', day: 'numeric' })} · {published.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</time>}</div>
          <div className="card__actions">
            <button type="button" className="read-btn" onClick={e => { e.stopPropagation(); onRead(article) }}>Read & Summarize →</button>
            <a className="source-link" href={article.url} target="_blank" rel="noopener noreferrer" onClick={e => e.stopPropagation()} aria-label="Open original article" title="Open original article"><ArrowUpRight size={16} /></a>
            <button
              type="button"
              className={`icon-btn icon-btn--translate ${isTranslated ? 'icon-btn--translated' : ''}`}
              onClick={handleTranslateClick}
              disabled={isTranslating}
              title={isTranslated ? 'Show original' : 'Translate to Hindi'}
              aria-label={isTranslated ? 'Show original' : 'Translate to Hindi'}
            >
              {isTranslating ? '…' : isTranslated ? 'A' : 'अ'}
            </button>
            {isSavedView ? (
              <button type="button" className="icon-btn icon-btn--remove" onClick={e => { e.stopPropagation(); onRemove(article.id) }} disabled={isBusy} aria-label="Remove saved story" title="Remove from saved"><Trash2 size={15} /></button>
            ) : (
              <>
                <button type="button" className="icon-btn" onClick={e => { e.stopPropagation(); onSave(article) }} disabled={isBusy} title={isBookmarked ? "Saved — change collection" : "Save story"} aria-label={isBookmarked ? "Saved — change collection" : "Save story"} aria-pressed={isBookmarked}>{isBusy ? '…' : isBookmarked ? <Check size={16} /> : <Bookmark size={15} />}</button>
                <button type="button" className="icon-btn" onClick={e => { e.stopPropagation(); onShare(article) }} title="Share" aria-label="Share story"><Share2 size={15} /></button>
              </>
            )}
          </div>
        </div>
      </article>
    )
  }

  return (
    <article className="card card--grid" onClick={() => onRead(article)}>
      <div ref={imageRef} className="card__img-wrap">
        {!imageFailed ? <img referrerPolicy="no-referrer" src={imageUrl} alt="" loading="lazy" onError={() => setFailedImage(imageUrl)} /> : <div className="story-placeholder"><Newspaper size={hero ? 68 : 40} strokeWidth={1} /><span>{article.source || 'The daily perspective'}</span><small>UPFEED / THE READING ROOM</small></div>}
      </div>
      <div className="card__body">
        <VerdictBadge verdict={article.factcheck?.verdict} />
        <h3 className={`card__title ${isTranslated ? 'card__title--hindi' : ''}`}><button className="title-button" onClick={e => { e.stopPropagation(); onRead(article) }}>{displayTitle}</button></h3>
        {displayDesc && <p className="card__desc card__desc--grid">{displayDesc}</p>}
        <div className="story-meta"><span className="card__source">{article.source || 'Saved story'}</span>{published && <time dateTime={published.toISOString()} title={published.toLocaleString()}>{published.toLocaleDateString([], { month: 'short', day: 'numeric' })} · {published.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</time>}</div>
        <div className="card__actions">
          <button type="button" className="read-btn read-btn--compact" onClick={e => { e.stopPropagation(); onRead(article) }}>Read →</button>
          <a className="source-link" href={article.url} target="_blank" rel="noopener noreferrer" onClick={e => e.stopPropagation()} aria-label="Open original article" title="Open original article"><ArrowUpRight size={16} /></a>
          <button
            type="button"
            className={`icon-btn icon-btn--translate ${isTranslated ? 'icon-btn--translated' : ''}`}
            onClick={handleTranslateClick}
            disabled={isTranslating}
            title={isTranslated ? 'Show original' : 'Translate to Hindi'}
            aria-label={isTranslated ? 'Show original' : 'Translate to Hindi'}
          >
            {isTranslating ? '…' : isTranslated ? 'A' : 'अ'}
          </button>
          {isSavedView ? (
            <button
              type="button"
              className="icon-btn icon-btn--remove"
              aria-label="Remove saved story"
              title="Remove from saved"
              onClick={e => { e.stopPropagation(); onRemove(article.id) }}
              disabled={isBusy}
            >
              {isBusy ? '…' : <Trash2 size={15} />}
            </button>
          ) : (
            <>
              <button type="button" className="icon-btn" onClick={e => { e.stopPropagation(); onSave(article) }} disabled={isBusy} title={isBookmarked ? "Saved — change collection" : "Save story"} aria-label={isBookmarked ? "Saved — change collection" : "Save story"} aria-pressed={isBookmarked}>{isBusy ? '…' : isBookmarked ? <Check size={16} /> : <Bookmark size={15} />}</button>
              <button type="button" className="icon-btn" onClick={e => { e.stopPropagation(); onShare(article) }} title="Share" aria-label="Share story"><Share2 size={15} /></button>
            </>
          )}
        </div>
      </div>
    </article>
  )
}

function isHttpUrl(value) {
  try {
    const url = new URL(value)
    return url.protocol === 'http:' || url.protocol === 'https:'
  } catch {
    return false
  }
}

function VerdictBadge({ verdict, onClick, expanded = false }) {
  const labels = {
    verified: 'Verified',
    reported: 'Reported',
    unverified: 'Unverified',
    disputed: 'Disputed',
  }
  const label = labels[verdict]
  if (!label) return null
  const className = `verdict-badge verdict-badge--${verdict}`
  if (!onClick) return <span className={className}>{label}</span>
  return (
    <button
      type="button"
      className={`${className} verdict-badge--interactive`}
      aria-expanded={expanded}
      onClick={onClick}
    >
      {label}<span aria-hidden="true">{expanded ? '−' : '+'}</span>
    </button>
  )
}
