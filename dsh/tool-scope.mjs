/**
 * TestCenter preset tool scope: keep a test session on the stc MCP tools,
 * ask_user_question, and skill only.
 *
 * DSH restricts tools per agent (`agent.ctx.tools.restrict({ allow })`), so this
 * preset row listens for the agents its preset creates and installs the filter
 * on each agent scope before the first model step. Restrictions intersect down
 * the scope chain and unwind with the agent scope.
 */
export const inject = ['tools', 'agentPresets'];

const PRESET_ID = 'testcenter';
const STC_PREFIX = 'mcp__stc__';
const STC_SHORT = new Set([
  'stc_api', 'stc_labs', 'stc_methods', 'stc_panic', 'stc_protocol',
  'stc_rfc2544', 'stc_rfc2889', 'stc_status', 'stc_stop', 'stc_traffic',
]);
const REQUIRED = ['ask_user_question', 'skill'];

function isStc(name) {
  return name.startsWith(STC_PREFIX) || STC_SHORT.has(name);
}

function warn(ctx, message) {
  const line = `testcenter tool scope: ${message}`;
  try {
    ctx.logger?.warn?.(line);
  } catch {
    // Diagnostics must never veto agent creation.
  }
  try {
    // Surfaces in the verification host log even when ctx.logger is absent.
    console.warn(line);
  } catch {
    // Ignore a closed host stdout.
  }
}

function enforce(ctx, agent) {
  let names;
  let preset;
  try {
    preset = ctx.agentPresets.presetForSession(agent.session);
  } catch (error) {
    warn(ctx, `cannot read the preset for ${agent.id}: ${error instanceof Error ? error.message : String(error)}`);
    return false;
  }
  if (preset !== PRESET_ID) return true; // Another preset's agent: leave its tools alone.
  try {
    names = ctx.tools.schemas(agent).map(schema => schema.name);
  } catch (error) {
    warn(ctx, `cannot read the published tools for ${agent.id}: ${error instanceof Error ? error.message : String(error)}`);
    return false;
  }
  const allow = names.filter(name => isStc(name) || REQUIRED.includes(name));
  const hasStc = allow.some(isStc);
  const missing = [...REQUIRED.filter(name => !allow.includes(name)), ...(hasStc ? [] : [`${STC_PREFIX}*`])];
  if (missing.length > 0) {
    warn(ctx, `cannot restrict ${agent.id} yet: missing ${missing.join(', ')}; visible=${names.join(',')}`);
    return false;
  }
  try {
    agent.ctx.tools.restrict({ allow });
    const after = ctx.tools.schemas(agent).map(schema => schema.name);
    warn(ctx, `restricted ${agent.id}: allow=${allow.join(',')} visibleBefore=${names.length} visibleAfter=${after.length}`);
    return true;
  } catch (error) {
    warn(ctx, `cannot restrict ${agent.id}: ${error instanceof Error ? error.message : String(error)}; visible=${names.join(',')}`);
    return false;
  }
}

export function apply(ctx) {
  // The preset scope is an ancestor of its agents, not the event target, so the
  // lifecycle listeners must be global and filter on the recorded preset.
  const waiting = new Set();
  ctx.on('agent/created', ({ agent }) => {
    if (enforce(ctx, agent)) return;
    waiting.add(agent);
    agent.ctx.effect(() => () => { waiting.delete(agent); });
  }, { global: true });
  ctx.on('tools/change', () => {
    for (const agent of [...waiting]) {
      if (enforce(ctx, agent)) waiting.delete(agent);
    }
  }, { global: true });
  ctx.on('agent/disposed', ({ agent }) => {
    waiting.delete(agent);
  }, { global: true });
}
