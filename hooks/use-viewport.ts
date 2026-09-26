'use client';
import { useEffect } from 'react';

// iOS keeps its layout viewport behind the software keyboard. Size working
// surfaces to the visible viewport, including Safari's own pan offset.
export function useVisibleViewport() {
  useEffect(() => {
    const viewport = window.visualViewport;
    const root = document.documentElement;
    let frame = 0;
    const update = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        // Preserve browser pinch zoom; moving the app underneath it is disorienting.
        if (viewport && Math.abs(viewport.scale - 1) > 0.05) return;
        root.style.setProperty(
          '--visible-height',
          `${viewport?.height ?? window.innerHeight}px`,
        );
        root.style.setProperty(
          '--visible-top',
          `${viewport?.offsetTop ?? 0}px`,
        );
        root.toggleAttribute(
          'data-compact-viewport',
          (viewport?.height ?? window.innerHeight) < 300,
        );
        root.toggleAttribute(
          'data-tiny-viewport',
          (viewport?.height ?? window.innerHeight) < 64,
        );
      });
    };
    update();
    viewport?.addEventListener('resize', update);
    viewport?.addEventListener('scroll', update);
    window.addEventListener('resize', update);
    return () => {
      cancelAnimationFrame(frame);
      viewport?.removeEventListener('resize', update);
      viewport?.removeEventListener('scroll', update);
      window.removeEventListener('resize', update);
      root.style.removeProperty('--visible-height');
      root.style.removeProperty('--visible-top');
      root.removeAttribute('data-compact-viewport');
      root.removeAttribute('data-tiny-viewport');
    };
  }, []);
}
