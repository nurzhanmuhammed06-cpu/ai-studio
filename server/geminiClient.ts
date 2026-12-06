import { GoogleGenAI, ThinkingLevel, Type } from '@google/genai';

let sharedAi: GoogleGenAI | null = null;
let sharedTtsAi: GoogleGenAI | null = null;

export function hasGeminiKey(): boolean {
  return Boolean(process.env.GEMINI_API_KEY?.trim());
}

export function getGeminiClient(): GoogleGenAI {
  const apiKey = process.env.GEMINI_API_KEY?.trim();
  if (!apiKey) {
    throw new Error(
      'Ключ GEMINI_API_KEY не задан. Добавьте его в панели Settings > Secrets, чтобы запускать модели Gemini.',
    );
  }
  if (!sharedAi) {
    sharedAi = new GoogleGenAI({
      apiKey,
      httpOptions: {
        headers: {
          'User-Agent': 'aistudio-build',
        },
      },
    });
  }
  return sharedAi;
}

export function getTtsGeminiClient(): GoogleGenAI {
  const apiKey = process.env.GEMINI_API_KEY?.trim();
  if (!apiKey) {
    throw new Error(
      'Ключ GEMINI_API_KEY не задан. Добавьте его в панели Settings > Secrets для синтеза речи Gemini TTS.',
    );
  }
  if (!sharedTtsAi) {
    sharedTtsAi = new GoogleGenAI({
      apiKey,
      apiVersion: 'v1beta',
      httpOptions: {
        headers: {
          'User-Agent': 'aistudio-build',
        },
      },
    });
  }
  return sharedTtsAi;
}

export async function generateGeminiText(options: {
  prompt: string;
  systemInstruction?: string;
  model?: 'gemini-4-hydrogen' | 'gemini-3.1-flash-lite';
  thinking?: 'low' | 'medium' | 'high' | 'xhigh';
  jsonMime?: boolean;
  useSearch?: boolean;
}): Promise<{ text: string; model: string; groundingUrls: Array<{ title: string; uri: string }> }> {
  const ai = getGeminiClient();
  const model = options.model ?? 'gemini-4-hydrogen';

  const config: Record<string, unknown> = {};
  if (options.systemInstruction) {
    config.systemInstruction = options.systemInstruction;
  }
  if (options.jsonMime) {
    config.responseMimeType = 'application/json';
  }
  if (options.useSearch) {
    config.tools = [{ googleSearch: {} }];
  }
  if (model === 'gemini-4-hydrogen' && options.thinking) {
    const levelMap: Record<string, ThinkingLevel> = {
      low: ThinkingLevel.LOW,
      medium: ThinkingLevel.MEDIUM,
      high: ThinkingLevel.HIGH,
      xhigh: ThinkingLevel.XHIGH,
    };
    config.thinkingConfig = { thinkingLevel: levelMap[options.thinking] };
  }

  const response = await ai.models.generateContent({
    model,
    contents: options.prompt,
    config,
  });

  const chunks = response.candidates?.[0]?.groundingMetadata?.groundingChunks ?? [];
  const groundingUrls: Array<{ title: string; uri: string }> = [];
  for (const ch of chunks) {
    if (ch.web?.uri) {
      groundingUrls.push({ title: ch.web.title ?? ch.web.uri, uri: ch.web.uri });
    }
  }

  return {
    text: (response.text ?? '').trim(),
    model,
    groundingUrls,
  };
}

export async function generateGeminiTTS(options: {
  text: string;
  voiceName?: 'Puck' | 'Charon' | 'Kore' | 'Fenrir' | 'Zephyr';
  style?: string;
  multiSpeaker?: Array<{ speaker: string; text: string; voice: 'Puck' | 'Charon' | 'Kore' | 'Fenrir' | 'Zephyr'; style?: string }>;
}): Promise<{ wavBase64: string; mimeType: string; model: string }> {
  const ttsAi = getTtsGeminiClient();

  if (options.multiSpeaker && options.multiSpeaker.length === 2) {
    const model = 'gemini-3.8-flash-tts';
    const response = await ttsAi.models.generateContent({
      model,
      contents: [
        {
          role: 'user',
          parts: options.multiSpeaker.map((line) => ({
            text: `${line.speaker}: ${line.text}`,
            speechMetadata: {
              speaker: line.speaker,
              style: line.style || 'Clear, expressive speaker',
            },
          })),
        },
      ],
      config: {
        responseModalities: ['AUDIO'],
        speechConfig: {
          multiSpeakerVoiceConfig: {
            speakerVoiceConfigs: options.multiSpeaker.map((line) => ({
              speaker: line.speaker,
              voiceConfig: {
                prebuiltVoiceConfig: { voiceName: line.voice },
              },
            })),
          },
        },
      },
    });

    const data = response.candidates?.[0]?.content?.parts?.[0]?.inlineData?.data;
    if (!data) {
      throw new Error('Gemini TTS не вернул аудиоданные.');
    }
    return { wavBase64: data, mimeType: 'audio/wav', model };
  }

  const model = 'gemini-3.8-flash-lite-tts';
  const response = await ttsAi.models.generateContent({
    model,
    contents: [
      {
        role: 'user',
        parts: [
          {
            text: options.text,
            ...(options.style ? { speechMetadata: { style: options.style } } : {}),
          },
        ],
      },
    ],
    config: {
      responseModalities: ['AUDIO'],
      speechConfig: {
        voiceConfig: {
          prebuiltVoiceConfig: { voiceName: options.voiceName ?? 'Kore' },
        },
      },
    },
  });

  const data = response.candidates?.[0]?.content?.parts?.[0]?.inlineData?.data;
  if (!data) {
    throw new Error('Gemini TTS не вернул аудиоданные.');
  }
  return { wavBase64: data, mimeType: 'audio/wav', model };
}

export async function transcribeGeminiAudio(options: {
  base64Data: string;
  mimeType: string;
}): Promise<{ text: string; model: string }> {
  const ai = getGeminiClient();
  const model = 'gemini-3.5-transcribe';
  const response = await ai.models.generateContent({
    model,
    contents: {
      parts: [
        { inlineData: { mimeType: options.mimeType, data: options.base64Data } },
        { text: 'Transcribe this audio accurately in its original language.' },
      ],
    },
  });
  return { text: (response.text ?? '').trim(), model };
}

export { Type };
