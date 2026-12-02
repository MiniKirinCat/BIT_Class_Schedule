import type { PreflightResult } from '../data/types';

interface PreflightSummaryProps {
  result: PreflightResult;
}

export function PreflightSummary({ result }: PreflightSummaryProps) {
  const mode =
    result.network.suggested === 'campus'
      ? '校园网'
      : result.network.suggested === 'webvpn'
        ? 'WebVPN'
        : result.network.suggested === 'auto'
          ? '自动'
          : '未知';
  const campusSelected = result.network.suggested === 'campus';
  const webvpnState = result.network.webvpn.reachable
    ? '可访问'
    : campusSelected
      ? '不可访问（校园网内可忽略）'
      : '不可访问';

  return (
    <div className="preflight-grid" role="status">
      <span className={result.keyring.available ? 'is-ok' : 'is-alert'}>
        Windows 凭据管理器：{result.keyring.available ? '可用' : '不可用'}
      </span>
      <span className={result.network.sso.reachable ? 'is-ok' : 'is-alert'}>
        统一身份认证：{result.network.sso.reachable ? '可访问' : '不可访问'}
      </span>
      <span className={result.network.course.reachable ? 'is-ok' : 'is-alert'}>
        教学中心直连：{result.network.course.reachable ? '可响应' : '不可响应'}
      </span>
      <span
        className={
          result.network.webvpn.reachable
            ? 'is-ok'
            : campusSelected
              ? 'muted'
              : 'is-alert'
        }
      >
        WebVPN：{webvpnState}
      </span>
      <span className="muted">网络判断：{mode}</span>
      {result.keyring.error && (
        <span className="is-alert">{result.keyring.error}</span>
      )}
      {result.network.sso.error && (
        <span className="is-alert">统一身份认证：{result.network.sso.error}</span>
      )}
      {result.network.course.error && (
        <span className="is-alert">教学中心直连：{result.network.course.error}</span>
      )}
      {!campusSelected && result.network.webvpn.error && (
        <span className="is-alert">WebVPN：{result.network.webvpn.error}</span>
      )}
    </div>
  );
}
