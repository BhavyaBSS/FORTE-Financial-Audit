import type { MovementStatus, Origin } from '../types/report';

export interface StatusMeta {
  label: string;
  /** CSS variable holding the RGB triplet */
  tone: string;
  filled: boolean;
  help: string;
}

export const STATUS: Record<MovementStatus, StatusMeta> = {
  verified: { label: 'Verified', tone: '--mint', filled: true, help: 'A quote was found word-for-word in the report and states the cause.' },
  partial: { label: 'Partly explained', tone: '--partial', filled: true, help: 'The verified quote supports only part of the movement.' },
  indirect: { label: 'Indirect', tone: '--amber', filled: true, help: 'The report states a related driver, not the cause of this exact line.' },
  unverified: { label: 'Not verified', tone: '--ink3', filled: false, help: 'The model proposed an answer, but its quote was not found word-for-word, so it is withheld.' },
  insufficient_evidence: { label: 'Withheld: not enough evidence', tone: '--ink2', filled: false, help: 'The report text does not explain this movement.' },
  llm_error: { label: 'AI unavailable', tone: '--ink2', filled: false, help: 'The AI service did not answer for this movement.' },
};

/** Words for where a number came from: shown in the source panel, never only as an icon. */
export const ORIGIN: Record<Origin, { short: string; long: string }> = {
  parser_vote: { short: 'Reader vote', long: 'At least two of the table readers agreed on this number.' },
  identity: { short: 'Accounting identity', long: 'Derived from an accounting identity (for example assets = liabilities + equity). It was not read from a row.' },
  single_candidate: { short: 'Single candidate', long: 'Only one possible row on the statement pages matched, so it was taken without a vote.' },
  model_read: { short: 'AI read', long: 'An AI read the page for this line. It was accepted only because the label and numbers appeared word-for-word on the page and passed the balance-sheet checks.' },
  auditor_entry: { short: 'Auditor entry', long: 'Typed in by you. It was not read from the report.' },
};
