import { FileText, Sparkles } from "lucide-react";
import { splitMessage } from "../../lib/attachments";
import type { Action, ChatMessage, QuestionCard, TripState } from "../../types";
import { BundleComparison } from "../blocks/BundleComparison";
import { BundleChart, DestinationChart } from "../blocks/Charts";
import { DestinationCards } from "../blocks/DestinationCards";
import { QuestionStack } from "../blocks/QuestionStack";
import { BriefChips, Notice, PlanDiff } from "../blocks/SmallBlocks";
import { TraceView } from "./TraceView";

type Props = {
  message: ChatMessage; active: boolean; trip?: TripState;
  onAction: (action: Action) => void; onAnswers: (actions: Action[], summary: string) => void; onOpenCart: () => void;
};

export function MessageView({ message, active, trip, onAction, onAnswers, onOpenCart }: Props) {
  if (message.role === "user") {
    const { body, files } = splitMessage(message.text);
    return (
      <div className="msg msg--user">
        {body && <div className="bubble">{body}</div>}
        {files.map((f, i) => (
          <details key={i} className="file-card">
            <summary><FileText size={15} /> {f.name}</summary>
            <pre>{f.content}</pre>
          </details>
        ))}
      </div>
    );
  }
  const questions = message.blocks.filter((b): b is QuestionCard => b.type === "question_card");
  let stackShown = false;
  return (
    <div className="msg msg--agent">
      <div className="msg__head">
        <span className="avatar" aria-hidden><Sparkles size={16} /></span>
        <div className="bubble">{message.text}</div>
      </div>
      <div className="msg__blocks">
        {message.blocks.map((block, i) => {
          switch (block.type) {
            case "brief_summary":
              return <BriefChips key={i} chips={block.chips} />;
            case "question_card":
              if (stackShown) return null;
              stackShown = true;
              return <QuestionStack key={i} cards={questions} active={active} onSubmit={onAnswers} />;
            case "destination_cards":
              return (
                <div key={i} className="msg__group">
                  <DestinationChart items={block.items} selectedId={trip?.brief.destination_id} nights={trip?.brief.nights} />
                  <DestinationCards items={block.items} rejected={block.rejected} active={active}
                    selectedId={trip?.brief.destination_id} nights={trip?.brief.nights}
                    onSelect={(id) => onAction({ type: "select_destination", destination_id: id })} />
                </div>
              );
            case "bundle_comparison":
              return (
                <div key={i} className="msg__group">
                  <BundleChart items={block.items} selectedId={trip?.selected_bundle_id} />
                  <BundleComparison items={block.items} active={active} selectedId={trip?.selected_bundle_id}
                    onSelect={(id) => onAction({ type: "select_bundle", bundle_id: id })} onOpenCart={onOpenCart} />
                </div>
              );
            case "plan_diff":
              return <PlanDiff key={i} changes={block.changes} />;
            case "notice":
              return <Notice key={i} level={block.level} text={block.text} />;
            default:
              return null;
          }
        })}
        {!!message.trace?.length && <TraceView steps={message.trace} />}
      </div>
    </div>
  );
}
