/** Pure committed history polling; delivery still requires fresh offers and ACKs. */
import { FeedClient, FeedError } from './client.mjs?rev=d003-2';
import { canonical, recordId } from './sse.mjs';
import { historyPage } from './history-view.mjs?rev=case-1';

export class HistoryFeedClient extends FeedClient {
  async batch(scope,limit){
    const cursor=await this.journal.cursor(scope);
    const query=new URLSearchParams({limit:String(limit),...(cursor?{after_id:recordId(cursor)}:{})});
    const value=await this.json(this.path+'/history?'+query);
    let page;
    try{page=historyPage(value,this.room,cursor,limit);}catch{throw new FeedError('feed_protocol_invalid');}
    for(const message of page.items){
      this.check();
      const offer=await this.json(this.path+'/feed/'+encodeURIComponent(message.message_id)+'/offer',{method:'POST'});
      if(!offer||canonical({message_id:offer.message_id,event:offer.event,payload:offer.payload})!==canonical(message))
        throw new FeedError('feed_protocol_invalid');
      await this.accept({id:message.message_id,event:'narration',explicitId:true,data:JSON.stringify(offer)},scope);
    }
    return page.has_more;
  }
}
