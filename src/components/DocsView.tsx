import { useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import type { DocSummary } from '../types.ts';

interface DocsViewProps {
  docs: DocSummary[];
}

export function DocsView({ docs }: DocsViewProps) {
  const [selectedSlug, setSelectedSlug] = useState<string>(docs[0]?.slug ?? 'readme');
  const activeDoc = docs.find((d) => d.slug === selectedSlug) ?? docs[0];

  if (!activeDoc) {
    return (
      <div className="bg-white border border-slate-200 rounded-lg p-8 text-center text-sm text-slate-500">
        Документы репозитория загружаются или не найдены.
      </div>
    );
  }

  return (
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
      <aside className="lg:col-span-4 bg-white border border-slate-200 rounded-lg overflow-hidden">
        <div className="px-4 py-3 border-b border-slate-200">
          <h2 className="text-sm font-semibold text-slate-900">Файлы репозитория</h2>
          <p className="text-xs text-slate-500 mt-0.5">Phase 0 · Research &amp; Architecture</p>
        </div>
        <div className="divide-y divide-slate-200">
          {docs.map((doc) => {
            const active = doc.slug === activeDoc.slug;
            return (
              <button
                key={doc.slug}
                type="button"
                onClick={() => setSelectedSlug(doc.slug)}
                className={`w-full text-left px-4 py-3 transition-colors ${
                  active ? 'bg-blue-50/70' : 'hover:bg-slate-50'
                }`}
              >
                <p className={`text-sm font-medium ${active ? 'text-blue-700' : 'text-slate-900'}`}>
                  {doc.title}
                </p>
                <p className="text-xs text-slate-500 mt-0.5 line-clamp-2">{doc.summary}</p>
                <p className="text-xs font-mono text-slate-400 mt-1">{doc.filename}</p>
              </button>
            );
          })}
        </div>
      </aside>

      <article className="lg:col-span-8 bg-white border border-slate-200 rounded-lg p-6 lg:p-8 overflow-x-auto">
        <div className="mb-4 text-xs font-mono text-slate-400">{activeDoc.filename}</div>
        <div className="markdown-body">
          <ReactMarkdown remarkPlugins={[remarkGfm]}>{activeDoc.content}</ReactMarkdown>
        </div>
      </article>
    </div>
  );
}
