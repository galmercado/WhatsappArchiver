/** Register the service worker so the viewer can be installed on a phone. It only ever caches app code (see public/sw.js). */
export function registerServiceWorker(
  nav: Pick<Navigator, "serviceWorker"> | undefined = typeof navigator === "undefined" ? undefined : navigator,
  secure: boolean = typeof window !== "undefined" && window.isSecureContext,
): Promise<ServiceWorkerRegistration | null> {
  if (!nav || !("serviceWorker" in nav) || !secure) return Promise.resolve(null);
  return nav.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => null);
}
