import { BaseEdge, getSmoothStepPath, type Edge, type EdgeProps } from "@xyflow/react";
import { memo } from "react";

export interface PulseData extends Record<string, unknown> {
  color: string;
  dashed: boolean;
  pulse: boolean; // a checkpoint just landed at this edge's target
  emphasis: boolean;
}

export type PulseEdgeT = Edge<PulseData, "pulse">;

function PulseEdgeImpl({ id, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, data }: EdgeProps<PulseEdgeT>) {
  const [path] = getSmoothStepPath({ sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, borderRadius: 8, offset: 14 });
  const color = data?.color ?? "var(--border-strong)";
  return (
    <>
      <BaseEdge
        id={id}
        path={path}
        style={{ stroke: color, strokeWidth: data?.emphasis ? 1.75 : 1.25, strokeDasharray: data?.dashed ? "4 3" : undefined, opacity: data?.emphasis ? 1 : 0.85 }}
      />
      {data?.pulse && (
        <circle r={2.5} fill={color} className="fv-pulse">
          <animateMotion dur="1.1s" repeatCount="3" path={path} />
        </circle>
      )}
    </>
  );
}

export const PulseEdge = memo(PulseEdgeImpl);
