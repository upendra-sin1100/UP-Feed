self.addEventListener('push', event => {
  let payload
  try {
    payload = event.data ? event.data.json() : {}
  } catch {
    payload = {}
  }
  const title = typeof payload.title === 'string' && payload.title
    ? payload.title
    : 'UpFeed'
  const options = {
    body: typeof payload.body === 'string' ? payload.body : '',
    icon: '/favicon.svg',
    data: { url: payload.url },
  }
  event.waitUntil(self.registration.showNotification(title, options))
})

self.addEventListener('notificationclick', event => {
  event.notification.close()
  const rawUrl = event.notification.data?.url
  if (typeof rawUrl !== 'string') return

  let url
  try {
    url = new URL(rawUrl)
  } catch {
    return
  }
  if (!['http:', 'https:'].includes(url.protocol)) return

  event.waitUntil(self.clients.openWindow(url.href))
})
