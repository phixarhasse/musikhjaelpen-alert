export async function playSound(url: string, volume: number): Promise<HTMLAudioElement> {
  const audio = new Audio(url);
  audio.volume = volume;
  try {
    await audio.play();
  } catch (error) {
    throw new Error(`Kunde inte spela ljudet: ${error instanceof Error ? error.message : String(error)}`);
  }
  return audio;
}

export function soundUrl(name: string): string {
  return `/media/sounds/${encodeURIComponent(name)}`;
}
