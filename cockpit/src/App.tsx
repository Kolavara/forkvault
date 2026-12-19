import { useEffect } from "react";
import { bootstrapToken } from "./api/auth";
import { TokenGate } from "./components/TokenGate";
import { Workbench } from "./components/Workbench";
import { connect, disconnect } from "./state/controller";
import { useCockpit } from "./state/store";

export function App() {
  const token = useCockpit((s) => s.token);
  const gate = useCockpit((s) => s.gate);

  useEffect(() => {
    const t = bootstrapToken();
    if (t) connect(t);
    else useCockpit.setState({ gate: "missing" });
    return () => disconnect();
  }, []);

  if (!token) return gate ? <TokenGate reason={gate} onSubmit={(t) => connect(t)} /> : null;
  return <Workbench />;
}
