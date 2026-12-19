// Caches the app shell only, so the app opens fast and offline. It never touches the API, MCP, the health
// check, bot pages or audio: those always go to the network.
const CACHE = 'quill-shell-v2'
const SHELL = [
  './', 'index.html', 'manifest.webmanifest', 'favicon.svg', 'icons/icon-192.png', 'icons/icon-512.png',
  'css/tokens.css', 'css/base.css', 'css/shell.css', 'css/views.css', 'js/theme-init.js', 'js/main.js',
]

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()))
})

self.addEventListener('activate', (event) => {
  event.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))).then(() => self.clients.claim()))
})

const NEVER = /^\/(api|v1|mcp|health|bot|__mock)(\/|$)/
const STATIC = /\.(?:js|css|svg|png|webmanifest|html)$/

self.addEventListener('fetch', (event) => {
  const req = event.request
  if (req.method !== 'GET') return
  const url = new URL(req.url)
  if (url.origin !== self.location.origin || NEVER.test(url.pathname) || req.headers.has('range')) return
  const isNav = req.mode === 'navigate'
  if (!isNav && !STATIC.test(url.pathname)) return
  // Network first, so a new version shows up at once; the cache answers when the server cannot.
  event.respondWith(fetch(req).then((res) => {
    if (res.ok && res.type === 'basic') { const copy = res.clone(); caches.open(CACHE).then((c) => c.put(isNav ? 'index.html' : req, copy)) }
    return res
  }).catch(() => caches.match(isNav ? 'index.html' : req).then((hit) => hit || Response.error())))
})
