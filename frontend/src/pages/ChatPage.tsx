import { type FormEvent, useState } from "react";

import type { ChatMessage } from "../api/types";
import { weatherGptApi } from "../api/weatherGpt";
import { AlertCard, RecommendationCard, WeatherCard } from "../components/dataCards";
import { ErrorState, LoadingState } from "../components/ui";
import { useVoiceInput } from "../hooks/useVoiceInput";

function messageSources(message: ChatMessage) {
  const sources =
    message.metadata?.knowledgeSources ?? message.metadata?.agricultural?.citations ?? [];
  const seen = new Set<string>();
  return sources.filter((source) => {
    const key = source.source_id ?? source.source_uri ?? source.title ?? source.publisher;
    if (!key || seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

export function ChatPage() {
  const [language, setLanguage] = useState("en-IN");
  const [text, setText] = useState("");
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [conversationId, setConversationId] = useState<string>();
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const voice = useVoiceInput((transcript) => setText((current) => `${current} ${transcript}`.trim()), language);
  const submit = async (event: FormEvent) => {
    event.preventDefault(); if (!text.trim()) return;
    setSending(true); setError(null);
    try { const response = await weatherGptApi.sendMessage({ content: text.trim(), language, conversationId }); setConversationId(response.conversationId); setMessages((current) => [...current, response.message]); setText(""); }
    catch (caught) { setError(caught instanceof Error ? caught.message : "Unable to send your message."); }
    finally { setSending(false); }
  };
  return <div className="page chat-page"><header className="page-header"><div><p className="eyebrow">Conversational help</p><h1>Ask WeatherGPT</h1><p>Ask in Marathi, Hindi, or English. Advice comes from backend data and decision rules.</p></div><label className="language-select">Language<select value={language} onChange={(event) => setLanguage(event.target.value)}><option value="mr-IN">मराठी</option><option value="hi-IN">हिन्दी</option><option value="en-IN">English</option></select></label></header><section className="chat-thread" aria-live="polite">{messages.length === 0 && <div className="chat-welcome"><span>🌦</span><h2>How can I help with your farm today?</h2><p>For example: “माझ्या कांद्याला आज पाणी द्यावे का?”</p></div>}{messages.map((message) => { const sources = messageSources(message); return <article key={message.id} className={`message message-${message.role}`}><p>{message.content}</p>{sources.length > 0 ? <ul className="message-sources" aria-label="Sources">{sources.map((source, index) => <li key={`${source.source_id ?? source.title ?? "source"}-${index}`}><span>{source.title ?? source.publisher ?? "Source"}</span>{source.publisher && source.title && <span> — {source.publisher}</span>}{source.source_uri && <>: <a href={source.source_uri} target="_blank" rel="noreferrer">{source.source_uri}</a></>}</li>)}</ul> : <p className="message-sources">No sources retrieved</p>}{message.cards?.map((card, index) => <div className="chat-card" key={`${message.id}-${index}`}>{card.recommendation && <RecommendationCard recommendation={card.recommendation} />}{card.weather && <WeatherCard weather={card.weather} />}{card.alert && <AlertCard alert={card.alert} />}</div>)}</article>; })}{sending && <LoadingState label="WeatherGPT is checking your farm data…" />}{error && <ErrorState message={error} />}</section><form className="chat-composer" onSubmit={submit}><textarea value={text} onChange={(event) => setText(event.target.value)} placeholder="Type your question…" aria-label="Your weather question" rows={2} /><div><button type="button" className="secondary-button" disabled={!voice.isSupported} aria-pressed={voice.isListening} onClick={voice.isListening ? voice.stop : voice.start}>{voice.isListening ? "■ Stop listening" : "🎙 Voice"}</button><button className="primary-button" disabled={sending || !text.trim()}>Send</button></div>{voice.isListening && <small role="status" aria-live="polite">Listening… speak now. Your transcript will appear in the text box.</small>}{voice.error && <small className="form-error" role="alert">{voice.error}</small>}{!voice.isSupported && <small role="status">Voice input is not available in this browser.</small>}</form></div>;
}
