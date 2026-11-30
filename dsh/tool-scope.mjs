/**
 * TestCenter preset tool scope: keep a test session on the stc MCP tools,
 * ask_user_question, and skill only.
 *
 * DSH restricts tools per agent (`agent.ctx.tools.restrict({ allow })`), so this
 * preset row listens for the agents its preset creates and installs the filter
 * on each agent scope before the first model step. Restrictions intersect down
 * the scope chain and unwind with the agent scope.
 */
export const inject = ['tools'];

const STC_PREFIX = 'mcp__stc__';
const REQUIRED = ['ask_user_question', 'skill'];

function warn(ctx, message) {
  try {
    ctx.logger?.warn?.(`testcenter tool scope: ${message}`);
  } catch {
    // Diagnostics must never veto agent creation.
  }
}

function enforce(ctx, agent) {
  let allow;
  try {
    allow = ctx.tools.schemas(agent)
      .map(schema => schema.name)
      .filter(name => name.startsWith(STC_PREFIX) || REQUIRED.includes(name));
  } catch (error) {
    warn(ctx, `cannot read the published tools for ${agent.id}: ${error instanceof Error ? error.message : String(error)}`);
    return false;
  }
  const hasStc = allow.some(name => name.startsWith(STC_PREFIX));
  const missing = [...REQUIRED.filter(name => !allow.includes(name)), ...(hasStc ? [] : [`${STC_PREFIX}*`])];
  if (missing.length > 0) {
    warn(ctx, `cannot restrict ${agent.id} yet: missing ${missing.join(', ')}`);
    return false;
  }
  try {
    agent.ctx.tools.restrict({ allow });
    return true;
  } catch (error) {
    warn(ctx, `cannot restrict ${agent.id}: ${error instanceof Error ? error.message : String(error)}`);
    return false;
  }
}

export function apply(ctx) {
  // Agents seen before their tool generation is published; retried on tools/change.
  const waiting = new Set();
  ctx.on('agent/created', ({ agent }) => {
    if (enforce(ctx, agent)) return;
    waiting.add(agent);
    agent.ctx.effect(() => () => { waiting.delete(agent); });
  });
  ctx.on('tools/change', () => {
    for (const agent of [...waiting]) {
      if (enforce(ctx, agent)) waiting.delete(agent);
    }
  });
}
