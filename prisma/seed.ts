import { PrismaClient } from "@prisma/client";
import * as fs from "fs";
import * as path from "path";

const prisma = new PrismaClient();

function toSlug(name: string, fallbackIndex: number): string {
  const cleaned = name
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9\s-]/g, "")
    .replace(/\s+/g, "-")
    .replace(/-+/g, "-")
    .replace(/^-|-$/g, "");
  return (cleaned || `meme-${fallbackIndex}`).slice(0, 180);
}

async function main() {
  const datasetPath = path.resolve(__dirname, "../backend/data/memes.json");
  let memes: any[] = [];
  if (fs.existsSync(datasetPath)) {
    try {
      const parsed = JSON.parse(fs.readFileSync(datasetPath, "utf-8"));
      memes = Array.isArray(parsed) ? parsed : parsed?.memes || [];
    } catch {
      memes = [];
    }
  }

  console.log(`Seeding ${memes.length} memes...`);

  await prisma.memeVote.deleteMany().catch(() => {});
  await prisma.memeUsage.deleteMany().catch(() => {});
  await prisma.searchLog.deleteMany().catch(() => {});
  await prisma.meme.deleteMany().catch(() => {});

  const usedSlugs = new Set<string>();
  let failed = 0;

  for (let i = 0; i < memes.length; i++) {
    const meme = memes[i];
    const name = meme.name || `Untitled Meme ${i + 1}`;
    const baseSlug = meme.slug || toSlug(name, i + 1);
    let slug = baseSlug;
    let suffix = 2;
    while (usedSlugs.has(slug)) {
      slug = `${baseSlug}-${suffix++}`;
    }
    usedSlugs.add(slug);

    const categoriesArr = Array.isArray(meme.categories)
      ? meme.categories
      : meme.category
        ? [meme.category]
        : ["reaction"];
    const emotionsArr = Array.isArray(meme.emotions)
      ? meme.emotions
      : meme.emotion
        ? [meme.emotion]
        : [];
    const keywordsArr = Array.isArray(meme.keywords) ? meme.keywords : [];

    try {
      await prisma.meme.create({
        data: {
          name,
          slug,
          category: categoriesArr[0] || "reaction",
          categories: JSON.stringify(categoriesArr),
          emotions: JSON.stringify(emotionsArr),
          dialogue: meme.dialogue || "",
          explanation: meme.explanation || "",
          keywords: JSON.stringify(keywordsArr),
          imageUrl: meme.image_url || meme.imageRef || null,
          gifUrl: meme.gif_url || meme.gifRef || null,
          mp4Url: meme.mp4_url || meme.videoRef || null,
          thumbUrl: meme.thumb_url || meme.thumbUrl || null,
          webpUrl: meme.webp_url || null,
          imageRef: meme.imageRef || meme.image_url || null,
          videoRef: meme.videoRef || meme.mp4_url || null,
          gifRef: meme.gifRef || meme.gif_url || null,
          altText: meme.alt_text || null,
          source: meme.source || "dataset",
          nsfw: Boolean(meme.nsfw),
          viralScore: meme.viralScore ?? meme.viral_score ?? 75.0,
          usageCount: meme.usageCount ?? meme.usage_count ?? 10,
          popularityScore: meme.popularityScore ?? meme.popularity_score ?? 0.0,
          upvotes: meme.upvotes ?? 5,
          downvotes: meme.downvotes ?? 0,
        },
      });
    } catch (err) {
      failed++;
      console.warn(`Failed seeding meme "${name}" (${slug}):`, err);
    }
  }

  const count = await prisma.meme.count().catch(() => 0);
  console.log(`Seeded ${count} memes successfully (${failed} failed).`);
}

main()
  .catch((e) => {
    console.error(e);
    process.exit(1);
  })
  .finally(() => prisma.$disconnect());
