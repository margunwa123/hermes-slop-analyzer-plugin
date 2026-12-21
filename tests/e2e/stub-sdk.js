// Minimal stand-in for @hermes/plugin-sdk, enough for the page to render in a plain browser.
import React from 'react'
export const ROUTES_AREA = 'routes'
export const SIDEBAR_NAV_AREA = 'sidebar.nav'
export const host = {}
export const Codicon = ({ name }) => React.createElement('i', { className: 'codicon codicon-' + name, 'aria-hidden': 'true' })
export const SearchField = ({ value, onChange, placeholder, onKeyDown, ...rest }) =>
  React.createElement('input', { value, placeholder, onChange: e => onChange(e.target.value), onKeyDown, 'aria-label': rest['aria-label'], autoFocus: true })
