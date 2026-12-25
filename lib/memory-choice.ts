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
    /** The names of the machines it runs on. */
    machines?: string[];
    /** Requests it is answering now. */
    active?: number;
    estimatedGiB: number;
  }[];
  /** The fewest models that make enough room, empty when none would do. */
  suggested?: string[];
};

// Forward only the scoped guard's structured, bounded model-selection response.
export function memoryChoice(value: unknown): MemoryChoice | undefined {
  const p = value as MemoryChoice | undefined;
  const number = (v: unknown) =>
    typeof v === 'number' && Number.isFinite(v) && v >= 0;
  const text = (v: unknown) => typeof v === 'string' && v.length <= 500;
  const texts = (v: unknown) =>
    Array.isArray(v) && v.length <= 100 && v.every(text);
  if (
    !p ||
    typeof p.token !== 'string' ||
    !/^[a-f0-9]{48}$/.test(p.token) ||
    !text(p.model) ||
    !text(p.name) ||
    !number(p.requiredGiB) ||
    !Array.isArray(p.machines) ||
    !p.machines.length ||
    p.machines.length > 64 ||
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
        m.nodes <= 64 &&
        (m.machine === undefined || text(m.machine)) &&
        (m.machines === undefined || texts(m.machines)) &&
        (m.active === undefined || number(m.active)) &&
        number(m.estimatedGiB),
    ) ||
    (p.suggested !== undefined && !texts(p.suggested))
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
    models: p.models.map(
      ({ id, name, nodes, machine, machines, active, estimatedGiB }) => ({
        id,
        name,
        nodes,
        machine,
        machines,
        active,
        estimatedGiB,
      }),
    ),
    suggested: p.suggested?.filter((id) => p.models.some((m) => m.id === id)),
  };
}
