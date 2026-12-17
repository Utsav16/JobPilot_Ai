// Which links may open. Every external link in the dashboard goes through linkInfo():
//   blocked  not http(s) (javascript:, data:, file:, relative, garbage): shown as text, never a link
//   demo     a made-up address (reserved names such as *.example, RFC 2606 / 6761), or any link inside synthetic demo
//            data (a fictional board on a real ATS host is still a dead page): shown as text with a "demo link" marker
//   open     everything else: opens in a new tab with rel="noopener noreferrer"
import { safeUrl } from './safe';

export type LinkKind = 'open' | 'demo' | 'blocked';
export interface LinkInfo { kind: LinkKind; url: string | null; host: string; reason: string }
export interface LinkPolicy {
  /** True when the data is synthetic (the bundled sample or a demo export): no link in it leads anywhere real. */
  syntheticData: boolean;
}

const RESERVED_TLDS = ['example', 'test', 'invalid', 'localhost'];
const RESERVED_DOMAINS = ['example.com', 'example.net', 'example.org'];

/** Hosts that can never resolve to a real page: *.example, *.test, *.invalid, *.localhost, example.com/.net/.org. */
export function isFictionalHost(host: string): boolean {
  const h = host.toLowerCase().replace(/\.$/, '');
  if (!h) return true;
  const tld = h.split('.').pop() ?? '';
  if (RESERVED_TLDS.includes(tld)) return true;
  return RESERVED_DOMAINS.some((d) => h === d || h.endsWith('.' + d));
}

export function hostOf(url: string): string {
  try {
    return new URL(url).hostname;
  } catch {
    return '';
  }
}

export function linkInfo(href: unknown, policy: LinkPolicy): LinkInfo {
  const url = safeUrl(href);
  if (!url) return { kind: 'blocked', url: null, host: '', reason: 'Only web links (http or https) can open. This one was hidden.' };
  const host = hostOf(url);
  if (isFictionalHost(host)) {
    return { kind: 'demo', url, host, reason: `Demo link: ${host} is a made-up address, so it does not open.` };
  }
  if (policy.syntheticData) {
    return { kind: 'demo', url, host, reason: `Demo link: this is sample data, so the page on ${host} does not exist. With your real data the link opens in a new tab.` };
  }
  return { kind: 'open', url, host, reason: '' };
}

/**
 * Does a demo.json hold synthetic data? Yes when its note says so, when it has no companies, or when at least a third
 * of the company and job hosts are made-up names (the Python demo and the bundled samples use *.example).
 */
export function looksSynthetic(raw: { note?: unknown; tables?: Record<string, unknown> } | null | undefined): boolean {
  if (!raw) return true;
  if (typeof raw.note === 'string' && /synthetic|fictional|sample|demo/i.test(raw.note)) return true;
  const tables = raw.tables ?? {};
  const hosts: string[] = [];
  const add = (v: unknown) => {
    const u = safeUrl(v);
    if (u) hosts.push(hostOf(u));
    else if (typeof v === 'string' && /^[a-z0-9.-]+\.[a-z]{2,}$/i.test(v.trim())) hosts.push(v.trim().toLowerCase());
  };
  for (const c of (Array.isArray(tables.companies) ? tables.companies : []) as Record<string, unknown>[]) { add(c?.website); add(c?.domain); }
  for (const j of (Array.isArray(tables.jobs) ? tables.jobs : []) as Record<string, unknown>[]) add(j?.url);
  if (hosts.length === 0) return true;
  const fictional = hosts.filter(isFictionalHost).length;
  return fictional / hosts.length >= 1 / 3;
}
