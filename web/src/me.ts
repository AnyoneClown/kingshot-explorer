import { createContext, useContext } from "react";

import type { Me } from "./types";

/** Who is signed in. The server decides the role; the page only hides what it would refuse. */
export const MeContext = createContext<Me | null>(null);

export function useMe(): Me {
  const me = useContext(MeContext);
  if (!me) throw new Error("useMe outside a signed-in page");
  return me;
}

export const useIsAdmin = (): boolean => useMe().role === "admin";
