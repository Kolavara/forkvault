import { CircleDot, Cpu, Database, FilePen, FileX, Globe, SquareTerminal, Wrench, type LucideProps } from "lucide-react";

/** Icon for a step's action kind (static JSX per kind: no components created during render). */
export function ActionIcon({ kind, ...props }: { kind: string | null | undefined } & LucideProps) {
  switch (kind) {
    case "tool.call":
      return <Wrench {...props} />;
    case "proc.exec":
      return <SquareTerminal {...props} />;
    case "fs.write":
      return <FilePen {...props} />;
    case "fs.delete":
      return <FileX {...props} />;
    case "db.execute":
      return <Database {...props} />;
    case "http.request":
      return <Globe {...props} />;
    case "llm.call":
      return <Cpu {...props} />;
    default:
      return <CircleDot {...props} />;
  }
}
