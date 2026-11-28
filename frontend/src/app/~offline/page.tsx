export default function OfflinePage() {
  return (
    <div className="min-h-[100dvh] bg-black text-white flex flex-col items-center justify-center p-6 text-center">
      <p className="text-xs font-semibold uppercase tracking-[0.2em] text-white/50 mb-3">ZRK Access</p>
      <h1 className="text-xl font-semibold mb-2">You are offline</h1>
      <p className="text-sm text-white/70 max-w-sm">
        Live gate monitoring requires an active network connection. Reconnect to resume access control.
      </p>
    </div>
  );
}
