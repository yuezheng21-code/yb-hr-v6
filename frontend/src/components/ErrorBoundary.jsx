import { Component } from 'react';
import { uiText } from '../i18n/uiText.js';

/**
 * Isolates render-time errors so a crash inside one page or background tab
 * never white-screens the entire multi-tab workspace.
 */
export default class ErrorBoundary extends Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  componentDidCatch(error, info) {
    if (typeof console !== 'undefined' && console.error) {
      console.error('[ErrorBoundary]', error, info?.componentStack || '');
    }
  }

  handleRetry = () => {
    this.setState({ error: null });
    if (typeof this.props.onReset === 'function') {
      this.props.onReset();
    }
  };

  render() {
    if (this.state.error) {
      return (
        <div
          role="alert"
          style={{
            padding: 24,
            margin: 16,
            border: '1px solid var(--bd)',
            borderRadius: 10,
            background: 'var(--sf)',
            display: 'grid',
            gap: 10,
            maxWidth: 520,
          }}
        >
          <div style={{ fontWeight: 600, fontSize: 15 }}>
            {uiText('请求失败，请稍后重试。')}
          </div>
          <div style={{ fontSize: 12, color: 'var(--tx2)', wordBreak: 'break-word' }}>
            {String(this.state.error?.message || this.state.error)}
          </div>
          <div style={{ display: 'flex', gap: 8 }}>
            <button type="button" className="b bp" onClick={this.handleRetry}>
              {uiText('点击重试')}
            </button>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}
