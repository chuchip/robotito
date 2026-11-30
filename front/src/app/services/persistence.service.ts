import { Injectable } from '@angular/core';
import { securityDTO } from '../model/security.dto';

@Injectable()
export class PersistenceService {
  private security: securityDTO={'user':'','authorization':''}
  private role: string = '';
  public uuid:string="";
  public clearLogin=false  
  public showSummary=false;
  public showNotes=false;
  private _swRatingEnabled=true;
  get swRatingEnabled(): boolean { return this._swRatingEnabled; }
  set swRatingEnabled(v: boolean) {
    this._swRatingEnabled = v;
    try { localStorage.setItem('rbt_rating_enabled', v ? '1' : '0'); } catch {}
  }
  private _swSpanishVoice = false;
  get swSpanishVoice(): boolean { return this._swSpanishVoice; }
  set swSpanishVoice(v: boolean) {
    this._swSpanishVoice = v;
    try { localStorage.setItem('rbt_spanish_voice', v ? '1' : '0'); } catch {}
  }

  constructor() {
    this.uuid = this.generateUuid();
    try {
      const ratingEnabled = localStorage.getItem('rbt_rating_enabled');
      if (ratingEnabled !== null) this._swRatingEnabled = ratingEnabled === '1';
    } catch {}
    try {
      const spanishVoice = localStorage.getItem('rbt_spanish_voice');
      if (spanishVoice !== null) this._swSpanishVoice = spanishVoice === '1';
    } catch {}
   }
  setAuthorization(authorization: string) {
    this.security.authorization=authorization 
  }
  setUser(user:string)
  {
    this.security.user=user
  }
  getUser():string 
  {
    return this.security.user
  }
  setRole(role: string) {
    this.role = role || '';
  }
  getRole(): string {
    return this.role;
  }
  isAdmin(): boolean {
    return this.role === 'admin';
  }
  getAuthorization(): string {
    if (! this.security)
      return ""
    if (! this.security.authorization)
      return "" 
    return  this.security.authorization 
  }
  private generateUuid(): string {
    // Generate a random UUID (version 4)
    return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, function(c) {
      const r = Math.random() * 16 | 0, v = c === 'x' ? r : (r & 0x3 | 0x8);
      return v.toString(16);
    });
  }
 /**
   * Expires default 1 day
   * If params.session is set and true expires is not added
   * If params.path is not set or value is not greater than 0 its default value will be root "/"
   * Secure flag can be activated only with https implemented
   * Examples of usage:
   * {service instance}.setCookie({name:'token',value:'abcd12345', session:true }); <- This cookie will not expire
   * {service instance}.setCookie({name:'userName',value:'John Doe', secure:true }); <- If page is not https then secure will not apply
   * {service instance}.setCookie({name:'niceCar', value:'red', expireDays:10 }); <- For all this examples if path is not provided default will be root
   */
 public setCookie(params: any) {
  let d: Date = new Date();
  d.setTime(
    d.getTime() +
      (params.expireDays ? params.expireDays : 1) * 24 * 60 * 60 * 1000
  );
  document.cookie =
    (params.name ? params.name : '') +
    '=' +
    (params.value ? params.value : '') +
    ';' +
    (params.session && params.session == true
      ? ''
      : 'expires=' + d.toUTCString() + ';') +
    'path=' +
    (params.path && params.path.length > 0 ? params.path : '/') +
    ';' +
    (location.protocol === 'https:' && params.secure && params.secure == true
      ? 'secure'
      : '');
}
  public getCookie(name: string) {
    let ca: Array<string> = document.cookie.split(';');
    console.log(document.cookie);
    let caLen: number = ca.length;
    let cookieName = `${name}=`;
    let c: string;

    for (let i: number = 0; i < caLen; i += 1) {
      c = ca[i].replace(/^\s+/g, '');
      if (c.indexOf(cookieName) == 0) {
        return c.substring(cookieName.length, c.length);
      }
    }
    return '';
  }

  public deleteCookie(cookieName:string) {
    this.setCookie({ name: cookieName, value: '', expireDays: -1 });
  }

  saveToLocalStorage() {
    localStorage.setItem('rbt_uuid', this.uuid);
    localStorage.setItem('rbt_authorization', this.getAuthorization());
    localStorage.setItem('rbt_user', this.getUser());
    localStorage.setItem('rbt_rating_enabled', this.swRatingEnabled ? '1' : '0');
  }

  restoreFromLocalStorage() {
    const uuid = localStorage.getItem('rbt_uuid');
    const authorization = localStorage.getItem('rbt_authorization');
    const user = localStorage.getItem('rbt_user');
    const ratingEnabled = localStorage.getItem('rbt_rating_enabled');
    if (uuid) this.uuid = uuid;
    if (authorization) this.setAuthorization(authorization);
    if (user) this.setUser(user);
    if (ratingEnabled !== null) this._swRatingEnabled = ratingEnabled === '1';
  }

  clearLocalStorage() {
    localStorage.removeItem('rbt_uuid');
    localStorage.removeItem('rbt_authorization');
    localStorage.removeItem('rbt_user');
    localStorage.removeItem('rbt_rating_enabled');
  }

  logout() {
    this.security = { user: '', authorization: '' };
    this.role = '';
    this.clearLocalStorage();
    this.deleteCookie('robotito-auth');
    this.clearLogin = true;
  }
}
