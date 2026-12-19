import { Component, StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.jsx'

/* A live feed is parsed JSON from a box this app does not control (see the
   row validation in App.jsx's mergeFeed). Validation catches a malformed row
   before it reaches render; this catches whatever validation missed, or any
   other render-time crash, so one bad reading takes down a tab's content,
   never the whole page to a blank white screen with no way back in. Deliberately
   has no dependency on App's own styles or tokens: if the crash is caused by
   those, this still has to render something. */
class ErrorBoundary extends Component {
  constructor(props) { super(props); this.state = { broke: false } }
  static getDerivedStateFromError() { return { broke: true } }
  componentDidCatch(error, info) { console.error('Kenya Pulse crashed:', error, info) }
  render() {
    if (!this.state.broke) return this.props.children
    return (
      <div style={{ fontFamily: 'system-ui, sans-serif', padding: 24, maxWidth: 480,
        margin: '40px auto', textAlign: 'center', color: '#171D1A' }}>
        <p style={{ fontSize: '1.125rem', fontWeight: 600, marginBottom: 8 }}>
          Something went wrong.
        </p>
        <p style={{ fontSize: '0.875rem', color: '#3F4945', marginBottom: 16 }}>
          A reading from today's feed broke the page. Reloading usually fixes it.
        </p>
        <button onClick={() => window.location.reload()}
          style={{ padding: '10px 20px', fontSize: '0.875rem', fontWeight: 600,
            background: '#237352', color: '#fff', border: 'none', borderRadius: 8,
            cursor: 'pointer' }}>
          Reload
        </button>
      </div>
    )
  }
}

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <ErrorBoundary>
      <App />
    </ErrorBoundary>
  </StrictMode>,
)
