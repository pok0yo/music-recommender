import {expect, test, type Page} from '@playwright/test';
import {validRecommendations} from '../../lib/contracts';
import {demoMeta, demoTracks} from '../../lib/fixtures';
import approved from '../../lib/approved-starters.json';

const [seed, candidate] = demoTracks;
const meta = {...demoMeta, data_mode:'real' as const};
const result = {...candidate, available_recommendations:0, rank:1,
  reason_code:'shared_listeners', explanation:'Test connection', shared_training_listeners:3,
  seed_training_listeners:5, candidate_training_listeners:5};
const legacy = {seed:{...seed, available_recommendations:1}, results:[result], alternatives:[],
  requested_limit:10, omitted_metadata_count:0, model_result_count:1, status:'limited', meta};

test('ranking contracts reject fallback, rank holes, unknown counts and Discover overlap',()=>{
  const discover = {...legacy, ranking:'discover'};
  expect(validRecommendations(legacy,'real')).toBe(true);
  expect(validRecommendations(legacy,'real','discover')).toBe(false);
  expect(validRecommendations(discover,'real')).toBe(false);
  expect(validRecommendations(discover,'real','discover')).toBe(true);
  for(const invalid of [{...result,rank:2},{...result,available_recommendations:null},
    {...result,canonical_recording_id:seed.canonical_recording_id},
    {...result,artist_credits:[...result.artist_credits,...seed.artist_credits]}]){
    expect(validRecommendations({...discover,results:[invalid]},'real','discover')).toBe(false);
  }
});

async function preparePage(page:Page){
  await page.emulateMedia({reducedMotion:'reduce'});
  await page.addInitScript(()=>{
    const original=HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext=function(this:HTMLCanvasElement,...args:Parameters<typeof original>){
      return String(args[0]).includes('webgl')?null:original.apply(this,args);
    } as typeof original;
  });
}

test('keyboard ranking selection, reseeding and history keep the demo mode and seed',async({page})=>{
  await preparePage(page);
  const first=approved.tracks[0].recording_id;
  await page.setViewportSize({width:390,height:844});
  await page.goto(`/?mode=demo&seed=${first}`);
  await expect(page.locator('.scene-loader')).toHaveCount(0);
  const mode=page.getByRole('combobox',{name:'Recommendation mode'});
  await mode.focus();
  await mode.press('End');
  await expect(mode).toHaveValue('discover');
  await expect(page.getByText('Illustrative demo ranking.')).toBeVisible();
  await expect(page).toHaveURL(/ranking=discover/);
  await expect(page.getByRole('button',{name:'More like this'})).toBeEnabled();
  await page.getByRole('button',{name:'More like this'}).click();
  await expect.poll(()=>new URL(page.url()).searchParams.get('seed')).not.toBe(first);
  await page.goBack();
  await expect.poll(()=>new URL(page.url()).searchParams.get('seed')).toBe(first);
  await expect(mode).toHaveValue('discover');
  await page.goBack();
  await expect(mode).toHaveValue('most_similar');
  await page.goForward();
  await page.reload();
  await expect(mode).toHaveValue('discover');
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(390);
});

test('a late mode response cannot replace a newer mode and unavailable modes recover explicitly',async({page})=>{
  await preparePage(page);
  let finishSlow:()=>void=()=>{};
  const slow=new Promise<void>(resolve=>{finishSlow=resolve;});
  await page.route('http://127.0.0.1:8000/**',async route=>{
    const url=new URL(route.request().url());
    if(!url.pathname.includes('/recommendations/'))return route.fulfill({json:{results:[seed],meta}});
    if(url.searchParams.get('ranking')==='balanced')return route.fulfill({status:409,json:{code:'ranking_unavailable'}});
    if(url.searchParams.get('ranking')==='discover'){
      await slow;
      await route.fulfill({json:{...legacy,ranking:'discover',results:[{...result,title:'Late result'}]}}).catch(()=>{});
      return;
    }
    return route.fulfill({json:legacy});
  });
  await page.goto(`/?seed=${seed.recording_id}`);
  await expect(page.locator('.scene-loader')).toHaveCount(0);
  const mode=page.getByRole('combobox',{name:'Recommendation mode'});
  const started=page.waitForRequest(request=>request.url().includes('ranking=discover'));
  await mode.selectOption('discover');
  await started;
  await mode.selectOption('balanced');
  await expect(page.getByRole('region',{name:'Player display'}).getByRole('alert')).toContainText('Switch to Most Similar');
  finishSlow();
  await page.getByRole('button',{name:'Switch to Most Similar'}).click();
  await expect(page.locator('.rack-readout h2')).toHaveText(candidate.title);
  await expect(page.getByText('Late result',{exact:true})).toHaveCount(0);
  await expect(mode).toHaveValue('most_similar');
  await expect(page.getByRole('button',{name:'More like this'})).toBeDisabled();
});
