import { Deck } from '@/components/deck';
import { AuthPanel } from '@/components/auth-panel';
import { sitesIdentity } from '@/lib/auth-runtime';
import { getChatGPTUser, isOwner } from './chatgpt-auth';

export const dynamic = 'force-dynamic';

export default async function Home() {
  try {
    const user = await getChatGPTUser();
    return isOwner(user) ? (
      <Deck />
    ) : (
      <AuthPanel ownerOnly={!!user} chatgpt={sitesIdentity()} />
    );
  } catch {
    return <AuthPanel unavailable chatgpt={sitesIdentity()} />;
  }
}
