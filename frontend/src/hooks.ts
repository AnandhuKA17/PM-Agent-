import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { api, type User } from "./api";

export const UserContext = createContext<User>({ email: "", name: "", role: "", is_admin: false });

export function useUser() {
  return useContext(UserContext);
}

type Loaded<T> = { data: T | null; error: string; loading: boolean; reload: () => Promise<void> };

/** Loads a JSON resource, optionally re-polling while `poll(data)` is true. */
export function useResource<T>(path: string | null, poll?: (data: T) => boolean): Loaded<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(Boolean(path));
  const pollRef = useRef(poll);
  pollRef.current = poll;

  const reload = useCallback(async () => {
    if (!path) return;
    try {
      setData(await api<T>(path));
      setError("");
    } catch (exc) {
      setError((exc as Error).message);
    } finally {
      setLoading(false);
    }
  }, [path]);

  useEffect(() => {
    setLoading(Boolean(path));
    void reload();
  }, [reload, path]);

  useEffect(() => {
    if (!data || !pollRef.current?.(data)) return;
    const timer = window.setTimeout(() => void reload(), 3000);
    return () => window.clearTimeout(timer);
  }, [data, reload]);

  return { data, error, loading, reload };
}

type Toast = { id: number; tone: "ok" | "error"; text: string };

export const ToastContext = createContext<(tone: Toast["tone"], text: string) => void>(() => {});

export function useToast() {
  return useContext(ToastContext);
}

export function useToastState() {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const push = useCallback((tone: Toast["tone"], text: string) => {
    const id = Date.now() + Math.random();
    setToasts((list) => [...list, { id, tone, text }]);
    window.setTimeout(() => setToasts((list) => list.filter((t) => t.id !== id)), 5000);
  }, []);
  return { toasts, push };
}
