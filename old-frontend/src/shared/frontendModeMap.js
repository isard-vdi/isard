export const VUE2_TO_VUE3 = {
  desktops: '/frontend/desktops',
  templates: '/frontend/templates',
  deployments: '/frontend/deployments',
  deployment_desktops: '/frontend/deployments/:id',
  deployment_videowall: '/frontend/deployments/:id/videowall',
  media: '/frontend/media',
  recycleBins: '/frontend/recycle-bin',
  recycleBin: '/frontend/recycle-bin/:id',
  profile: '/frontend/profile',
  booking: '/frontend/bookings/:type/:id',
  Planning: '/frontend/planning',
  bookingsummary: '/frontend/bookings/summary'
}

// The new frontend sends the user back here for these, so `actual` mode must not redirect them.
export const VUE2_ONLY_ROUTES = new Set([])

export function isVue2OnlyRoute (name) {
  return Boolean(name && VUE2_ONLY_ROUTES.has(name))
}

export const EDIT_FORM_ROUTES = new Set([
  'desktopsnew',
  'templatenew',
  'templateduplicate',
  'deploymentsnew',
  'deploymentEdit',
  'medianew',
  'newfrommedia',
  'domainedit'
])

// Same origin, so also read by the new frontend and by the webapp sidebar.
const PREFERRED_FRONTEND_KEY = 'preferredFrontend'

export function setPreferredFrontend (value) {
  localStorage.setItem(PREFERRED_FRONTEND_KEY, value)
}

export function clearPreferredFrontend () {
  localStorage.removeItem(PREFERRED_FRONTEND_KEY)
}

export function hasVue3Equivalent (name) {
  return Boolean(name && VUE2_TO_VUE3[name])
}

export function honoursPreferredFrontend (mode) {
  return mode === 'all' || mode === 'hidden'
}

export function resolveVue3Path (route) {
  if (!route || !route.name) return null
  const template = VUE2_TO_VUE3[route.name]
  if (!template) return null
  return template.replace(/:([a-zA-Z]+)/g, (_, param) => {
    const value = route.params && route.params[param]
    return typeof value === 'string' ? value : ''
  })
}
