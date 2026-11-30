import React from 'react';
import type { Metadata } from 'next';
import { getTrending, type MemeResult } from '../../../lib/api';
import { TrendingClient } from './TrendingClient';

export const revalidate = 3600; // ISR: 1 hour

export const metadata: Metadata = {
  title: 'Trending Memes — MemeGPT',
  description: 'Top trending memes across the internet, updated hourly with AI virality scoring.',
  openGraph: {
    title: 'Trending Memes — MemeGPT',
    description: 'Top trending memes across the internet, updated hourly with AI virality scoring.',
  },
};

export default async function TrendingPage() {
  let initialMemes: MemeResult[] = [];
  try {
    initialMemes = await getTrending('all', 20);
  } catch {
    initialMemes = [];
  }

  return <TrendingClient initialMemes={initialMemes} initialCategory="all" />;
}
