'use client';
import { createContext, useContext } from 'react';
import { DEFAULT_PRODUCT_NAME } from '@/lib/product-name';

const ProductName = createContext(DEFAULT_PRODUCT_NAME);

export function ProductNameProvider({
  name,
  children,
}: {
  name: string;
  children: React.ReactNode;
}) {
  return <ProductName value={name}>{children}</ProductName>;
}

export function useProductName() {
  return useContext(ProductName);
}
