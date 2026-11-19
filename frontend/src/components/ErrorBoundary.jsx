import { Component } from 'react';
import { uiText } from '../i18n/uiText.js';
import { isPageLoadError } from '../services/lazyPage.js';

/**
 * Isolates render-time errors so a crash inside one page or background tab
 * never white-screens the entire multi-tab workspace.
 *
 * A page whose file could not be fetched (a release since this browser loaded the app, or no connection) cannot be
 * tried again in place: the box says so and offers to reload the app instead of a retry that would do nothing.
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
      const notLoaded = isPageLoadError(this.state.error);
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
            {uiText(notLoaded ? '这个页面没能打开' : '请求失败，请稍后重试。')}
          </div>
          <div style={{ fontSize: 12, color: 'var(--tx2)', wordBreak: 'break-word' }}>
            {notLoaded
              ? uiText('系统刚更新过，或者网络断了。刷新后就能打开；别的页面里没保存的内容请先保存。')
              : String(this.state.error?.message || this.state.error)}
          </div>
          <div style={{ display: 'flex', gap: 8 }}>
            {notLoaded
              ? <button type="button" className="b bp" onClick={() => window.location.reload()}>{uiText('刷新页面')}</button>
              : <button type="button" className="b bp" onClick={this.handleRetry}>{uiText('点击重试')}</button>}
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}
