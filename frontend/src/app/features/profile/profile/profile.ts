import { Component, inject, OnInit, signal } from '@angular/core';
import { UserService } from '../user.service';
import { ProfileEdit } from '../profile-edit/profile-edit';
import { RouterLink } from '@angular/router';
import { TranslatePipe } from '@ngx-translate/core';
import { UiAlert, UiAvatar, UiButton, UiCard, UiIcon, UiPageHeader, UiSpinner } from '@shared/ui';
import { UserProfile } from '@core/models/user.model';
import { HttpClient } from '@angular/common/http';
import { environment } from '@env/environment';


@Component({
  selector: 'app-profile',
  imports: [ProfileEdit, RouterLink, TranslatePipe, UiAlert, UiAvatar, UiButton, UiCard, UiIcon, UiPageHeader, UiSpinner],
  templateUrl: './profile.html',
})
export class Profile implements OnInit {
  private readonly userService = inject(UserService);

  readonly profile = signal<UserProfile | null>(null);
  readonly error = signal<string | null>(null);

  isEditing = signal(false);
  private readonly http = inject(HttpClient);
  readonly apiKey = signal<string | null>(null);
  readonly apiKeyError = signal(false);

  generateApiKey(): void {
    this.apiKeyError.set(false);
    this.http.post<{ key: string }>(`${environment.apiUrl}/api-keys/`, { name: 'default' }).subscribe({
      next: (res) => this.apiKey.set(res.key),
      error: () => this.apiKeyError.set(true),
    });
  }

  startEdit(): void {
    this.isEditing.set(true);
  }

  onProfileUpdated(updated: UserProfile): void {
    this.profile.set(updated);
    this.isEditing.set(false);
  }

  ngOnInit() {
    this.userService.getMe().subscribe({
      next: (data) => this.profile.set(data),
      error: () => this.error.set('PROFILE.LOAD_FAILED'),
    });
  }
}
