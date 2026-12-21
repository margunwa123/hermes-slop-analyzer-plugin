import React from 'react'
import { createRoot } from 'react-dom/client'
import plugin from '../../desktop/plugin.js'
let page
plugin.register({
  rest: path => fetch('/api/plugins/slop-analyzer' + path).then(async r => {
    if (!r.ok) { let d = r.status; try { d = (await r.json()).detail } catch {} throw new Error(String(d)) }
    return r.json()
  }),
  registerMany: cs => { page = cs.find(c => c.id === 'page') }
})
const root = createRoot(document.getElementById('root'))
const mount = () => root.render(React.createElement(React.Fragment, null, page.render()))
mount()
// Lets tests mimic Desktop leaving the page and coming back.
window.__sa = { unmount: () => root.render(null), mount }
