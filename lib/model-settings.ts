import type { Model } from './deck-types';

export function outputLimit(model: Model) {
  return Math.min(32768, Math.max(1, model.context - 1));
}
export function modelDefaults(model?: Model) {
  return {
    temperature: 0.7,
    top_p: 1,
    max_tokens: model
      ? Math.min(4096, Math.max(128, Math.floor(model.context / 4)))
      : 4096,
    ...model?.defaults,
  };
}
export function reasoningBody(
  model: Model,
  effort?: string,
  thinking?: boolean,
) {
  const kwargs: Record<string, string | boolean> = {};
  if (effort && model.capabilities?.effortLevels.includes(effort))
    kwargs.reasoning_effort = effort;
  if (thinking !== undefined && model.capabilities?.thinking)
    kwargs[model.capabilities.thinkingKey || 'enable_thinking'] = thinking;
  if (model.capabilities?.reasoningFormat === 'top-level') {
    const { reasoning_effort: reasoningEffort, ...rest } = kwargs;
    return { ...rest, ...(reasoningEffort ? { reasoningEffort } : {}) };
  }
  return Object.keys(kwargs).length ? { chat_template_kwargs: kwargs } : {};
}

export function openCodeConfig(baseURL: string, model: Model, app: string) {
  const defaults = modelDefaults(model);
  const variants: Record<string, unknown> = {};
  for (const effort of model.capabilities?.effortLevels || [])
    variants[effort] = reasoningBody(
      model,
      effort,
      model.capabilities?.thinking ? true : undefined,
    );
  if (model.capabilities?.thinking) {
    variants.thinking = reasoningBody(model, defaults.reasoning_effort, true);
    variants.fast = reasoningBody(model, undefined, false);
  }
  return {
    $schema: 'https://opencode.ai/config.json',
    model: 'model-deck/' + model.id,
    small_model: 'model-deck/' + model.id,
    provider: {
      'model-deck': {
        npm: '@ai-sdk/openai-compatible',
        name: app + ' LAN',
        options: { baseURL },
        models: {
          [model.id]: {
            name: model.name,
            ...(model.capabilities?.thinking ||
            model.capabilities?.effortLevels.length
              ? { reasoning: true }
              : {}),
            limit: { context: model.context, output: defaults.max_tokens },
            options: {
              temperature: defaults.temperature,
              top_p: defaults.top_p,
              ...(defaults.seed !== undefined ? { seed: defaults.seed } : {}),
              ...reasoningBody(
                model,
                defaults.reasoning_effort,
                defaults.thinking,
              ),
            },
            ...(Object.keys(variants).length ? { variants } : {}),
          },
        },
      },
    },
  };
}
