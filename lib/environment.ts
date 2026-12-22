type Environment = Record<string, string | undefined>;

// A deployment made while Model Deck was called Ownlight keeps its OWNLIGHT_
// settings. A MODEL_DECK_ value, including an empty one, wins.
export function modelDeckEnvironment(values: Environment): Environment {
  const renamed = Object.entries(values)
    .filter(([key]) => key.startsWith('OWNLIGHT_'))
    .map(([key, value]) => [key.replace('OWNLIGHT_', 'MODEL_DECK_'), value]);
  return { ...Object.fromEntries(renamed), ...values };
}
