export type MemoryChoice = {
  token: string;
  model: string;
  name: string;
  requiredGiB: number;
  machines: { name: string; availableGiB: number; neededGiB: number }[];
  models: {
    id: string;
    name: string;
    nodes: number;
    machine?: string;
    estimatedGiB: number;
  }[];
};

// Forward only the scoped guard's structured, bounded model-selection response.
export function memoryChoice(value: unknown): MemoryChoice | undefined {
  const p = value as MemoryChoice | undefined;
  const number = (v: unknown) =>
    typeof v === 'number' && Number.isFinite(v) && v >= 0;
  const text = (v: unknown) => typeof v === 'string' && v.length <= 500;
  if (
    !p ||
    typeof p.token !== 'string' ||
    !/^[a-f0-9]{48}$/.test(p.token) ||
    !text(p.model) ||
    !text(p.name) ||
    !number(p.requiredGiB) ||
    !Array.isArray(p.machines) ||
    !p.machines.length ||
    p.machines.length > 8 ||
    !p.machines.every(
      (m) => m && text(m.name) && number(m.availableGiB) && number(m.neededGiB),
    ) ||
    !Array.isArray(p.models) ||
    !p.models.length ||
    p.models.length > 100 ||
    !p.models.every(
      (m) =>
        m &&
        text(m.id) &&
        text(m.name) &&
        Number.isInteger(m.nodes) &&
        m.nodes >= 1 &&
        m.nodes <= 8 &&
        (m.machine === undefined || text(m.machine)) &&
        number(m.estimatedGiB),
    )
  )
    return undefined;
  return {
    token: p.token,
    model: p.model,
    name: p.name,
    requiredGiB: p.requiredGiB,
    machines: p.machines.map(({ name, availableGiB, neededGiB }) => ({
      name,
      availableGiB,
      neededGiB,
    })),
    models: p.models.map(({ id, name, nodes, machine, estimatedGiB }) => ({
      id,
      name,
      nodes,
      machine,
      estimatedGiB,
    })),
  };
}
