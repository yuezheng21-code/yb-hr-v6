// What the shared "loading" spinner says when it stays up (components/Spinner.jsx).

/** A request failed and the spinner is still up after this long: the page did not handle it, say so. */
export const FAILED_GRACE = 2500;
/** Nothing failed, but the spinner has been up this long: say that it is slow and offer a reload. */
export const STILL_LOADING_AFTER = 15000;

/** Is this failed request (services/api.js: { method, status }) a reason for a page not to appear?
 *  Only a read that was refused or that the server failed on. "Not found" and "not valid" are ordinary answers many
 *  pages work with (no clock record yet, nothing to show), and a failed save is not why a page is still loading. */
export const stopsLoading = failure => !!failure && (failure.method || 'GET') === 'GET' && (failure.status === 403 || failure.status >= 500);

/** failure: the request that failed while the spinner was up, or null when nothing failed and it is only slow. */
export function stalledNote(failure) {
  if (!failure) return { failed: false, text: '比平时慢，可以再等一下，或者刷新页面。' };
  if (failure.status === 403) return { failed: true, title: '这个页面没有加载出来', text: '你的账号没有这项内容的权限。' };
  return { failed: true, title: '这个页面没有加载出来', text: '可能是网络断了，或者服务器暂时出错。刷新后再试。' };
}
