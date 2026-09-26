export const DEFAULT_PRODUCT_NAME = 'Ownlight';

// OWNLIGHT_NAME optionally customizes a deployment’s displayed name.
export function productName(setting: unknown) {
  return (
    (typeof setting === 'string' && setting.trim()) || DEFAULT_PRODUCT_NAME
  );
}

// For file names the app offers to save, such as "ownlight-<task>.patch".
export function productSlug(name: string) {
  return (
    name
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-|-$/g, '') || 'ownlight'
  );
}
