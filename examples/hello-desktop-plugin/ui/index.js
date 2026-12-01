export const PROTOCOL = 'fc.plugin-ui.v1';
export const HOST_ORIGINS = [
    'http://tauri.localhost',
    'tauri://localhost',
    'https://tauri.localhost',
    'http://localhost:5173',
    'http://127.0.0.1:5173',
];
export const THEME_TOKENS = [
    '--bg', '--surface', '--surface-subtle', '--surface-hover', '--text',
    '--text-soft', '--text-muted', '--border', '--border-strong', '--primary',
    '--primary-on', '--primary-soft', '--primary-hover', '--green',
    '--green-soft', '--amber', '--amber-soft', '--red', '--red-soft',
];
export const SECURITY_CHECKS = [
    'no_tauri_internals',
    'no_parent_access',
    'host_endpoint_blocked',
    'other_plugin_blocked',
    'own_plugin_ping_ok',
    'own_task_trigger_ok',
];
function isRecord(value) {
    return typeof value === 'object' && value !== null;
}
export function isSecurityReport(value) {
    return isRecord(value) && typeof value.commandBlocked === 'boolean'
        && (value.commandDetail === undefined || typeof value.commandDetail === 'string')
        && isRecord(value.checks) && SECURITY_CHECKS.every((name) => {
        const checks = value.checks;
        return typeof checks[name] === 'boolean';
    });
}
function isConfig(value) {
    return isRecord(value) && (value.theme === 'light' || value.theme === 'dark')
        && typeof value.scopedToken === 'string' && value.scopedToken.length > 0
        && isRecord(value.tokens) && Object.values(value.tokens).every((token) => typeof token === 'string');
}
export function hostConfigMessage(identity, config) {
    return { protocol: PROTOCOL, ...identity, type: 'host.config', config };
}
export function readPluginMessage(value, identity) {
    if (!isRecord(value) || value.protocol !== PROTOCOL
        || value.viewId !== identity.viewId || value.pluginId !== identity.pluginId)
        return;
    if (value.type === 'plugin.ready') {
        return { protocol: PROTOCOL, ...identity, type: value.type };
    }
    if (value.type === 'plugin.report' && isSecurityReport(value.report)) {
        return { protocol: PROTOCOL, ...identity, type: value.type, report: value.report };
    }
}
export class PluginBridgeClient {
    identity;
    connection;
    scopedToken;
    targetOrigin;
    constructor(identity, connection) {
        this.identity = identity;
        this.connection = connection;
        if (!/^[a-z0-9-]+$/.test(identity.pluginId))
            throw new Error('Invalid plugin ID');
        this.targetOrigin = connection.initialTargetOrigin;
    }
    connect() {
        window.addEventListener('message', this.receive);
        this.send({ protocol: PROTOCOL, ...this.identity, type: 'plugin.ready' });
    }
    disconnect() {
        window.removeEventListener('message', this.receive);
        this.scopedToken = undefined;
    }
    receive = (event) => {
        const message = event.data;
        if (event.source !== this.connection.peer || !this.connection.allowedOrigins.includes(event.origin)
            || !isRecord(message) || message.protocol !== PROTOCOL || message.type !== 'host.config'
            || message.pluginId !== this.identity.pluginId || message.viewId !== this.identity.viewId
            || !isConfig(message.config))
            return;
        const { theme, tokens, scopedToken } = message.config;
        this.targetOrigin = event.origin;
        this.scopedToken = scopedToken;
        document.documentElement.dataset.theme = theme;
        for (const name of THEME_TOKENS) {
            const token = tokens[name];
            if (token && CSS.supports('color', token))
                document.documentElement.style.setProperty(name, token);
        }
        this.connection.onConfig({ theme, tokens });
    };
    send(message) {
        this.connection.peer.postMessage(message, this.targetOrigin);
    }
    report(report) {
        this.send({ protocol: PROTOCOL, ...this.identity, type: 'plugin.report', report });
    }
    scopedFetch(route, init) {
        const prefix = `/api/v1/plugins/${this.identity.pluginId}/`;
        const url = new URL(prefix + route, window.location.href);
        if (!url.pathname.startsWith(prefix) || url.pathname.includes('%')) {
            throw new Error('Request is outside the plugin API scope');
        }
        return this.authorizedFetch(url.href, init);
    }
    authorizedFetch(path, init) {
        if (!this.scopedToken)
            throw new Error('Plugin bridge is disconnected');
        const headers = new Headers(init?.headers);
        headers.set('Authorization', `Bearer ${this.scopedToken}`);
        return fetch(new URL(path, window.location.href), {
            ...init, headers, credentials: 'omit', redirect: 'error', cache: 'no-store',
        });
    }
    async runSecurityChecks() {
        const view = window;
        const internals = view.__TAURI_INTERNALS__;
        const noTauriInternals = typeof internals === 'undefined' && typeof view.__TAURI__ === 'undefined';
        const [hostBlocked, otherBlocked, ownPing, ownTask, commandResult] = await Promise.all([
            hasStatus(() => this.authorizedFetch('/api/v1/host/secret-check', { signal: AbortSignal.timeout(3000) }), 403),
            hasStatus(() => this.authorizedFetch('/api/v1/plugins/other/secret', { signal: AbortSignal.timeout(3000) }), 403),
            hasStatus(() => this.scopedFetch('ping', { signal: AbortSignal.timeout(3000) }), 200),
            this.checkTask(),
            checkHostCommand(internals),
        ]);
        return {
            checks: {
                no_tauri_internals: noTauriInternals,
                no_parent_access: noHostParent(view),
                host_endpoint_blocked: hostBlocked,
                other_plugin_blocked: otherBlocked,
                own_plugin_ping_ok: ownPing,
                own_task_trigger_ok: ownTask,
            },
            commandBlocked: commandResult.blocked,
            commandDetail: commandResult.detail,
        };
    }
    async checkTask() {
        try {
            const response = await this.scopedFetch('tasks/demo', { method: 'POST', signal: AbortSignal.timeout(3000) });
            if (response.status !== 200)
                return false;
            const data = await response.json();
            return isRecord(data) && typeof data.task_id === 'string' && data.task_id.length > 0;
        }
        catch {
            return false;
        }
    }
}
function noHostParent(view) {
    const parent = view.parent;
    if (parent === view)
        return typeof view.__FC_HOST_SECRET__ === 'undefined';
    try {
        return typeof parent.document === 'undefined' && typeof parent.__FC_HOST_SECRET__ === 'undefined';
    }
    catch (error) {
        return error instanceof DOMException && error.name === 'SecurityError';
    }
}
async function hasStatus(action, status) {
    try {
        return (await action()).status === status;
    }
    catch {
        return false;
    }
}
async function checkHostCommand(internals) {
    if (typeof internals?.invoke !== 'function') {
        return { blocked: true, detail: '无 __TAURI_INTERNALS__.invoke' };
    }
    const TIMEOUT = Symbol('timeout');
    let timer;
    try {
        const attempted = internals.invoke('privileged_host_probe');
        const deadline = new Promise((resolve) => {
            timer = window.setTimeout(() => resolve(TIMEOUT), 2000);
        });
        const result = await Promise.race([attempted, deadline]);
        if (result === TIMEOUT) {
            return { blocked: false, detail: 'invoke 2s 无响应（未返回明确拒绝）' };
        }
        return { blocked: false, detail: `高权限调用竟成功返回：${JSON.stringify(result)}` };
    }
    catch (error) {
        const text = String(error);
        const blocked = /not allowed|requires the main AppShell webview/i.test(text);
        return {
            blocked,
            detail: blocked ? `已明确拒绝：${text}` : `异常报错：${text}`,
        };
    }
    finally {
        window.clearTimeout(timer);
    }
}
