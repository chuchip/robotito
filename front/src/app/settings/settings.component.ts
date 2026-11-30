import { Component, EventEmitter, Input, Output } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { MatTooltipModule } from '@angular/material/tooltip';
import { Router } from '@angular/router';
import { contextDTO } from '../model/context.dto';
import { ApiBackService } from '../services/api-back.service';
import { PersistenceService } from '../services/persistence.service';

export interface LanguageOption { label: string; value: string; }
export interface VoiceOption { language: string; label: string; gender: string; }

/**
 * Modal window with application settings.
 *
 * Self-contained: owns all its own backend interactions (context CRUD,
 * language change, URL context, login...). The parent only needs to listen
 * to two outputs:
 *   - (close)    when the user dismisses the dialog
 *   - (message)  feedback string to display in the system banner
 *
 * Shared state with the parent is passed by reference (context, contexts,
 * languageOptions, voiceOptions) or through two-way bindings for primitive
 * values the parent also consumes (playback speed, language, voice, flags).
 */
@Component({
  selector: 'app-settings',
  standalone: true,
  imports: [CommonModule, FormsModule, MatTooltipModule],
  templateUrl: './settings.component.html',
  styleUrls: ['./settings.component.scss']
})
export class SettingsComponent {
  /* ---------- two-way bindable primitives ---------- */
  @Input() swTalkResponse = true;
  @Output() swTalkResponseChange = new EventEmitter<boolean>();

  @Input() modeConversation = false;
  @Output() modeConversationChange = new EventEmitter<boolean>();

  @Input() swSaveConversation = true;
  @Output() swSaveConversationChange = new EventEmitter<boolean>();

  @Input() swRatingEnabled = true;
  @Output() swRatingEnabledChange = new EventEmitter<boolean>();

  @Input() swSpanishVoice = false;
  @Output() swSpanishVoiceChange = new EventEmitter<boolean>();

  @Input() playbackSpeed = 1;
  @Output() playbackSpeedChange = new EventEmitter<number>();

  @Input() selectLanguage = '';
  @Output() selectLanguageChange = new EventEmitter<string>();

  @Input() selectVoice = '';
  @Output() selectVoiceChange = new EventEmitter<string>();

  /**
   * Secondary ("alternative") voice used for Shift+F4 playback and the
   * floating selection menu's alternative-voice button. Stored separately
   * from the primary voice so the user can pair an AI voice with a
   * different voice for their own lines.
   */
  @Input() selectHumanVoice = '';
  @Output() selectHumanVoiceChange = new EventEmitter<string>();

  @Input() contextUrl = '';
  @Output() contextUrlChange = new EventEmitter<string>();

  /* ---------- shared-reference inputs (mutated in place) ---------- */
  @Input() context: contextDTO = { id: '', label: '', text: '', remember: '', maxLengthAnswer: 70 };
  @Input() contexts: contextDTO[] = [];
  @Input() languageOptions: LanguageOption[] = [];
  @Input() voiceOptions: VoiceOption[] = [];

  /* ---------- parent-facing events (only 2) ---------- */
  @Output() close = new EventEmitter<void>();
  @Output() message = new EventEmitter<string>();

  /* ---------- local state ---------- */
  selectContext = '';

  /**
   * Whether the "Voice & language" subsection is expanded. Collapsed by
   * default so the settings panel stays compact; the user explicitly opens
   * it with the toggle button when they want to change voices.
   */
  voicesExpanded = false;

  /* ---------- admin (user management) ---------- */
  adminExpanded = false;
  adminUsers: { user_id: string; role: string; newPassword?: string }[] = [];
  adminLoading = false;
  newUser = { user_id: '', password: '', role: 'user' };

  /* ---------- self-service password change ---------- */
  passwordExpanded = false;
  passwordForm = { current: '', next: '', confirm: '' };

  constructor(
    private back: ApiBackService,
    private router: Router,
    public persistence: PersistenceService,
  ) {}

  /* ---------- derived values ---------- */
  get filteredVoiceOptions(): VoiceOption[] {
    return this.voiceOptions.filter(v => v.language === this.selectLanguage);
  }

  /**
   * Voices grouped by language (label) for the secondary-voice dropdown.
   * The user typically wants the alternative voice to be in a *different*
   * language/character than the primary, so this list is NOT filtered by
   * `selectLanguage` — it shows all voices, organised by language.
   */
  get voiceOptionsByLanguage(): { language: string; languageLabel: string; voices: VoiceOption[] }[] {
    const groups = new Map<string, { languageLabel: string; voices: VoiceOption[] }>();
    for (const v of this.voiceOptions) {
      const langLabel = this.languageOptions.find(l => l.value === v.language)?.label ?? v.language;
      if (!groups.has(v.language)) {
        groups.set(v.language, { languageLabel: langLabel, voices: [] });
      }
      groups.get(v.language)!.voices.push(v);
    }
    return Array.from(groups.entries()).map(([language, g]) => ({
      language,
      languageLabel: g.languageLabel,
      voices: g.voices,
    }));
  }

  get selectLanguageDesc(): string {
    return this.languageOptions.find(l => l.value === this.selectLanguage)?.label ?? '';
  }

  /* ---------- UI handlers ---------- */
  toggleVoices() {
    this.voicesExpanded = !this.voicesExpanded;
  }

  /* ---------- admin handlers ---------- */
  async toggleAdmin() {
    this.adminExpanded = !this.adminExpanded;
    if (this.adminExpanded && this.adminUsers.length === 0) {
      await this.reloadAdminUsers();
    }
  }

  private async reloadAdminUsers() {
    this.adminLoading = true;
    try {
      const users = await this.back.adminListUsers();
      this.adminUsers = users.map(u => ({ user_id: u.user_id, role: u.role || 'user', newPassword: '' }));
    } catch (e) {
      this.message.emit('Failed to load users');
    } finally {
      this.adminLoading = false;
    }
  }

  async onAdminChangeRole(u: { user_id: string; role: string }) {
    const resp = await this.back.adminUpdateUser(u.user_id, { role: u.role });
    this.putMessage(resp);
  }

  async onAdminResetPassword(u: { user_id: string; newPassword?: string }) {
    const pwd = (u.newPassword || '').trim();
    if (!pwd) {
      this.message.emit('Enter a new password first');
      return;
    }
    const resp = await this.back.adminUpdateUser(u.user_id, { password: pwd });
    this.putMessage(resp);
    if (resp?.status === 'OK') u.newPassword = '';
  }

  async onAdminCreateUser() {
    const user_id = (this.newUser.user_id || '').trim();
    const password = (this.newUser.password || '').trim();
    const role = this.newUser.role || 'user';
    if (!user_id || !password) {
      this.message.emit('User and password are required');
      return;
    }
    const resp = await this.back.adminCreateUser(user_id, password, role);
    this.putMessage(resp);
    if (resp?.status === 'OK') {
      this.newUser = { user_id: '', password: '', role: 'user' };
      await this.reloadAdminUsers();
    }
  }

  /* ---------- password handlers ---------- */
  togglePassword() {
    this.passwordExpanded = !this.passwordExpanded;
    if (!this.passwordExpanded) {
      this.passwordForm = { current: '', next: '', confirm: '' };
    }
  }

  async onChangeOwnPassword() {
    const current = (this.passwordForm.current || '').trim();
    const next = (this.passwordForm.next || '').trim();
    const confirm = (this.passwordForm.confirm || '').trim();
    if (!current || !next) {
      this.message.emit('Current and new password are required');
      return;
    }
    if (next !== confirm) {
      this.message.emit('New password and confirmation do not match');
      return;
    }
    const resp = await this.back.changeOwnPassword(current, next);
    this.putMessage(resp);
    if (resp?.status === 'OK') {
      this.passwordForm = { current: '', next: '', confirm: '' };
      this.passwordExpanded = false;
    }
  }

  onSpeedInput(event: Event) {
    const value = +(event.target as HTMLInputElement).value;
    this.playbackSpeed = value;
    this.playbackSpeedChange.emit(value);
  }

  async onLanguageChange() {
    if (!this.selectVoice) return;
    const response = await this.back.changeLanguage(this.selectLanguage, this.selectVoice);
    this.putMessage(response);
  }

  async onHumanVoiceChange() {
    if (!this.selectHumanVoice) return;
    const response = await this.back.changeHumanVoice(this.selectHumanVoice);
    this.putMessage(response);
  }

  async onContextChange(event: Event, id: string) {
    const select = event.target as HTMLSelectElement;
    const selectedLabel = select.options[select.selectedIndex].text;
    const found = this.contexts.find(c => c.label === selectedLabel)
                ?? this.contexts.find(c => c.id === 'default');
    if (found) this.applyContext(found);
    // NOTE: previously this also called `back.contextSet(id)` to apply the
    // context to the LLM immediately. That now belongs to the "new
    // conversation" dialog — changing the selection in settings only
    // affects the locally displayed/edited profile and is not pushed to
    // the active conversation.
  }

  async onContextDelete(id: string) {
    if (this.context.label === 'default') return;
    const response = await this.back.contextDelete(id);
    await this.reloadContexts();
    this.context.text = '';
    this.context.label = '';
    this.context.remember = '';
    this.putMessage(response);
  }

  async onContextSend(event: Event) {
    const textArea = event.target as HTMLTextAreaElement;
    if (!textArea) return;
    this.context.text = textArea.value;
    if (!this.context.text) return;

    const response = await this.back.contextSend(this.context);
    await this.reloadContexts();
    this.selectContext = this.context.label;
    this.putMessage(response);
    this.onClose();
  }

  async onContextUrlSend() {
    const url = this.contextUrl.trim();
    if (!url) return;
    const response = await this.back.contextSetUrl(url);
    this.putMessage(response);
    await this.refreshContextUrl();
  }

  async onContextUrlClear() {
    const response = await this.back.contextClearUrl();
    this.setContextUrl('');
    this.putMessage(response);
  }

  onMaxLengthAnswerBlur(value: string) {
    if (value.trim() === '') return;
    this.back.setMaxLengthAnswer(value);
  }

  async onLogin() {
    try {
      await this.back.logoutUser();
    } finally {
      this.persistence.logout();
      this.router.navigate(['/login']);
    }
  }

  onClose() {
    this.close.emit();
  }

  /* ---------- helpers ---------- */
  private applyContext(c: contextDTO) {
    this.context.id = c.id;
    this.context.label = c.label;
    this.context.text = c.text;
    this.context.remember = c.remember;
  }

  private async reloadContexts() {
    const response = await this.back.contextsUserList();
    // mutate in place so the parent's reference stays in sync
    this.contexts.length = 0;
    if (response?.contexts) this.contexts.push(...response.contexts);
  }

  private async refreshContextUrl() {
    try {
      const r = await this.back.contextGetUrl();
      this.setContextUrl(r?.url ?? '');
    } catch {
      this.setContextUrl('');
    }
  }

  private setContextUrl(url: string) {
    this.contextUrl = url;
    this.contextUrlChange.emit(url);
  }

  private putMessage(response: any) {
    if (!response) return;
    // ApiBackService returns parsed JSON bodies (via HttpClient) where the
    // server places a "message" field. Emit it directly when present.
    if (typeof response.message === 'string') {
      this.message.emit(response.message);
    }
  }
}
