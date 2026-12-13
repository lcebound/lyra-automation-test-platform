#include "LyraTestAgentNativeBot.h"

#include "AISystem.h"
#include "Components/SceneComponent.h"
#include "Engine/BlueprintGeneratedClass.h"
#include "Engine/SCS_Node.h"
#include "Engine/SimpleConstructionScript.h"
#include "Engine/World.h"
#include "EngineUtils.h"
#include "GenericTeamAgentInterface.h"
#include "Perception/AIPerceptionComponent.h"
#include "Perception/AIPerceptionSystem.h"
#include "Perception/AISenseConfig.h"
#include "Perception/AISenseConfig_Sight.h"
#include "Perception/AISense_Damage.h"
#include "BehaviorTree/BehaviorTree.h"
#include "BehaviorTree/BehaviorTreeComponent.h"
#include "BehaviorTree/BlackboardComponent.h"
#include "BehaviorTree/Blackboard/BlackboardKeyType_Vector.h"
#include "BehaviorTree/Tasks/BTTask_MoveTo.h"
#include "Character/LyraHealthComponent.h"
#include "EnvironmentQuery/EnvQuery.h"
#include "EnvironmentQuery/EnvQueryInstanceBlueprintWrapper.h"
#include "EnvironmentQuery/EnvQueryOption.h"
#include "EnvironmentQuery/EnvQueryTypes.h"
#include "EnvironmentQuery/Generators/EnvQueryGenerator_PerceivedActors.h"
#include "EnvironmentQuery/Items/EnvQueryItemType_Actor.h"
#include "EnvironmentQuery/Items/EnvQueryItemType_Point.h"
#include "EnvironmentQuery/Tests/EnvQueryTest_Distance.h"
#include "Equipment/LyraEquipmentManagerComponent.h"
#include "GameFramework/PlayerController.h"
#include "GameFramework/Pawn.h"
#include "GenericPlatform/GenericPlatformInputDeviceMapper.h"
#include "InputCoreTypes.h"
#include "Inventory/LyraInventoryItemInstance.h"
#include "Inventory/LyraInventoryManagerComponent.h"
#include "NavigationPath.h"
#include "NavigationSystem.h"
#include "UObject/UnrealType.h"
#include "UObject/UObjectHash.h"
#include "Weapons/LyraRangedWeaponInstance.h"
#include "Teams/LyraTeamAgentInterface.h"

namespace
{
bool Alive(const APawn* Pawn)
{
    const auto* Health = IsValid(Pawn) ? ULyraHealthComponent::FindHealthComponent(Pawn) : nullptr;
    return Health && !Health->IsDeadOrDying() && Health->GetHealth() > 0.f;
}

ULyraInventoryItemInstance* WeaponItem(APawn* Pawn)
{
    auto* Equipment = Pawn ? Pawn->FindComponentByClass<ULyraEquipmentManagerComponent>() : nullptr;
    auto* Weapon = Equipment ? Equipment->GetFirstInstanceOfType<ULyraRangedWeaponInstance>() : nullptr;
    return Weapon ? Cast<ULyraInventoryItemInstance>(Weapon->GetInstigator()) : nullptr;
}

int32 Ammo(APawn* Pawn)
{
    auto* Item = WeaponItem(Pawn);
    const FGameplayTag Tag = FGameplayTag::RequestGameplayTag(TEXT("Lyra.ShooterGame.Weapon.MagazineAmmo"), false);
    return Item && Tag.IsValid() ? Item->GetStatTagStackCount(Tag) : INDEX_NONE;
}

ULyraTestAgentNativeBotComponent* Bot(UBehaviorTreeComponent& Brain)
{
    return Brain.GetOwner() ? Brain.GetOwner()->FindComponentByClass<ULyraTestAgentNativeBotComponent>() : nullptr;
}

// Only clone transient runtime objects. Never edit native assets or other bots' trees.
void AdaptQueryObjects(UObject* Object)
{
    for (TFieldIterator<FProperty> It(Object->GetClass()); It; ++It)
    {
        if (auto* Property = CastField<FClassProperty>(*It))
        {
            UClass* Value = Cast<UClass>(Property->GetObjectPropertyValue_InContainer(Object));
            if (Value && Value->GetPathName().Contains(TEXT("EQS_Context_TargetEnemy")))
                Property->SetObjectPropertyValue_InContainer(Object, ULyraTestAgentBotTargetContext::StaticClass());
        }
    }
    if (Object->IsA<UEnvQueryGenerator_PerceivedActors>())
    {
        // The stock generator requires IAIPerceptionListenerInterface on its context actor.
        // Change that lookup only; keep native sense, radius, actor class and memory semantics.
        auto* Context = FindFProperty<FClassProperty>(Object->GetClass(), TEXT("ListenerContext"));
        check(Context);
        Context->SetObjectPropertyValue_InContainer(Object, ULyraTestAgentBotListenerContext::StaticClass());
    }
    TArray<UObject*> Children;
    GetObjectsWithOuter(Object, Children, EGetObjectsFlags::None);
    for (UObject* Child : Children) AdaptQueryObjects(Child);
}

void AdaptQueryReferences(UStruct* Type, void* Data, UBehaviorTree* Tree,
    TMap<UEnvQuery*, UEnvQuery*>& Queries)
{
    for (TFieldIterator<FProperty> It(Type); It; ++It)
    {
        if (auto* Struct = CastField<FStructProperty>(*It))
            AdaptQueryReferences(Struct->Struct, Struct->ContainerPtrToValuePtr<void>(Data), Tree, Queries);
        else if (auto* Property = CastField<FObjectPropertyBase>(*It))
        {
            auto* Source = Cast<UEnvQuery>(Property->GetObjectPropertyValue_InContainer(Data));
            if (!Source) continue;
            UEnvQuery*& Copy = Queries.FindOrAdd(Source);
            if (!Copy)
            {
                Copy = DuplicateObject<UEnvQuery>(Source, Tree);
                AdaptQueryObjects(Copy);
            }
            Property->SetObjectPropertyValue_InContainer(Data, Copy);
        }
    }
}

void AdaptComposite(UBTCompositeNode* Node, UBehaviorTree* Tree,
    TMap<UEnvQuery*, UEnvQuery*>& Queries)
{
    for (auto& Service : Node->Services)
    {
        const FString Name = Service->GetClass()->GetName();
        FName Operation;
        if (Name.StartsWith(TEXT("BTS_Shoot"))) Operation = TEXT("Shoot");
        else if (Name.StartsWith(TEXT("BTS_CheckAmmo"))) Operation = TEXT("Ammo");
        else if (Name.StartsWith(TEXT("BTS_ReloadWeapon"))) Operation = TEXT("Reload");
        else if (Name.StartsWith(TEXT("BTS_SetFocus")))
        {
            const auto* FocusProperty = FindFProperty<FBoolProperty>(Service->GetClass(), TEXT("SetFocus"));
            Operation = FocusProperty && FocusProperty->GetPropertyValue_InContainer(Service) ? TEXT("Focus") : TEXT("ClearFocus");
        }
        if (!Operation.IsNone())
        {
            auto* Replacement = NewObject<ULyraTestAgentBotService>(Tree);
            Replacement->Operation = Operation;
            Replacement->NodeName = Service->NodeName;
            Service = Replacement;
        }
        else AdaptQueryReferences(Service->GetClass(), Service, Tree, Queries);
    }
    for (FBTCompositeChild& Child : Node->Children)
    {
        if (Child.ChildComposite) AdaptComposite(Child.ChildComposite, Tree, Queries);
        else if (auto* Move = Cast<UBTTask_MoveTo>(Child.ChildTask))
        {
            auto* Replacement = NewObject<ULyraTestAgentBotMoveTo>(Tree);
            Replacement->SetGoalKey(Move->GetSelectedBlackboardKey());
            Replacement->NodeName = Move->NodeName;
            Child.ChildTask = Replacement;
        }
        else if (Child.ChildTask)
            AdaptQueryReferences(Child.ChildTask->GetClass(), Child.ChildTask, Tree, Queries);
    }
}
}

const TCHAR* ULyraTestAgentNativeBotComponent::NativeTreePath()
{
    return TEXT("/ShooterCore/Bot/BT/BT_Lyra_Shooter_Bot.BT_Lyra_Shooter_Bot");
}

ULyraTestAgentNativeBotComponent::ULyraTestAgentNativeBotComponent()
{
    PrimaryComponentTick.bCanEverTick = true;
}

UBehaviorTree* ULyraTestAgentNativeBotComponent::AdaptNativeTree(UObject* Outer, UBehaviorTree* Source, FString& Error)
{
    if (!Source || !Source->RootNode || !Source->BlackboardAsset)
    {
        Error = TEXT("native Lyra shooter behavior tree/EQS assets are missing; cook /ShooterCore/Bot");
        return nullptr;
    }
    auto* Copy = DuplicateObject<UBehaviorTree>(Source, Outer);
    Copy->SetFlags(RF_Transient);
    TMap<UEnvQuery*, UEnvQuery*> Queries;
    AdaptComposite(Copy->RootNode, Copy, Queries);
    return Copy;
}

bool ULyraTestAgentNativeBotComponent::BuildNativeTree(FString& Error)
{
    auto* Source = LoadObject<UBehaviorTree>(nullptr, NativeTreePath());
    AdaptedTree = AdaptNativeTree(this, Source, Error);
    if (AdaptedTree)
    {
        // Keep the native EQS selection; expose the desired distance as its scoring reference.
        ForEachObjectWithOuter(AdaptedTree, [this](UObject* Object)
        {
            auto* Distance = Cast<UEnvQueryTest_Distance>(Object);
            if (Distance && Distance->DistanceTo == ULyraTestAgentBotTargetContext::StaticClass())
            {
                Distance->bDefineReferenceValue = true;
                Distance->ReferenceValue.DefaultValue = Config.PreferredCombatDistance;
            }
        }, EGetObjectsFlags::IncludeNestedObjects);
    }
    return AdaptedTree != nullptr;
}

void ULyraTestAgentNativeBotComponent::Start(const FLyraTestAgentLoadBotConfig& InConfig,
    FLyraTestAgentLoadBotController::FEventSink InSink)
{
    Stop();
    Config = InConfig;
    Sink = MoveTemp(InSink);
    StartedAt = FPlatformTime::Seconds();
    WaitingSince = StartedAt;
    ActionIndex = 0;
    bStarted = false;
    bWaiting = false;
    bRunning = true;
    FString Error;
    if (!BuildNativeTree(Error))
    {
        Report(TEXT("load_bot_failed"), Error);
        bRunning = false;
    }
}

void ULyraTestAgentNativeBotComponent::Stop()
{
    bRunning = false;
    ReleaseFire();
    if (Brain) { Brain->StopTree(EBTStopMode::Forced); Brain->DestroyComponent(); Brain = nullptr; }
    if (Blackboard) { Blackboard->DestroyComponent(); Blackboard = nullptr; }
    SuspendPerception();
    if (Perception) { Perception->DestroyComponent(); Perception = nullptr; }
    if (PerceptionListener) { PerceptionListener->Destroy(); PerceptionListener = nullptr; }
    ActivePawn.Reset();
    Sink = nullptr;
}

void ULyraTestAgentNativeBotComponent::EndPlay(const EEndPlayReason::Type Reason)
{
    Stop();
    Super::EndPlay(Reason);
}

APlayerController* ULyraTestAgentNativeBotComponent::Player() const { return Cast<APlayerController>(GetOwner()); }
APawn* ULyraTestAgentNativeBotComponent::LocalPawn() const { return Player() ? Player()->GetPawn() : nullptr; }
APawn* ULyraTestAgentNativeBotComponent::Target() const
{
    return Blackboard ? Cast<APawn>(Blackboard->GetValueAsObject(TEXT("TargetEnemy"))) : nullptr;
}

bool ULyraTestAgentNativeBotComponent::BeginPawn(APawn* Pawn)
{
    if (!UAISystem::GetCurrentSafe(GetWorld()) || !UNavigationSystemV1::GetCurrent(GetWorld()))
    {
        Report(TEXT("load_bot_failed"), TEXT("client AI/navigation systems unavailable; enable native BotClient runtime settings"));
        return false;
    }
    if (!Blackboard)
    {
        Blackboard = NewObject<UBlackboardComponent>(GetOwner());
        Blackboard->RegisterComponent();
        if (!Blackboard->InitializeBlackboard(*AdaptedTree->BlackboardAsset)) return false;
        Brain = NewObject<UBehaviorTreeComponent>(GetOwner());
        Brain->RegisterComponent();
        Brain->CacheBlackboardComponent(Blackboard);
    }
    if (!BeginPerception(Pawn)) return false;
    Blackboard->ClearValue(TEXT("TargetEnemy"));
    Blackboard->ClearValue(TEXT("MoveGoal"));
    Blackboard->SetValueAsObject(TEXT("SelfActor"), Pawn);
    Blackboard->SetValueAsBool(TEXT("OutOfAmmo"), false);
    ActivePawn = Pawn;
    PreviousPosition = Pawn->GetActorLocation();
    bFocus = false;
    bObserveShot = bObserveDamage = false;
    NextFireAt = NextReloadAt = 0;
    Brain->StartTree(*AdaptedTree, EBTExecutionMode::Looped);
    if (!Brain->IsRunning()) return false;
    Report(bStarted ? TEXT("load_bot_respawned") : TEXT("load_bot_started"),
        FString::Printf(TEXT("native_tree=%s; execution=PlayerController; sensing=LyraNativePerception; pawn=%s"), NativeTreePath(), *GetNameSafe(Pawn)));
    bStarted = true;
    bWaiting = false;
    return true;
}

void ULyraTestAgentNativeBotComponent::TickComponent(float DeltaTime, ELevelTick TickType, FActorComponentTickFunction* TickFunction)
{
    Super::TickComponent(DeltaTime, TickType, TickFunction);
    if (!bRunning) return;
    APawn* Pawn = LocalPawn();
    const double Now = FPlatformTime::Seconds();
    if (!Pawn || !Pawn->IsLocallyControlled() || !Alive(Pawn) || !WeaponItem(Pawn))
    {
        ReleaseFire();
        if (!bWaiting)
        {
            bWaiting = true;
            WaitingSince = Now;
            if (Brain) Brain->StopTree(EBTStopMode::Forced);
            SuspendPerception();
            if (bStarted) Report(TEXT("load_bot_waiting_respawn"), TEXT("waiting for combat-ready local pawn"));
        }
        if (Now - WaitingSince >= Config.ReadyTimeoutSeconds)
        {
            Report(TEXT("load_bot_failed"), TEXT("native bot pawn/weapon readiness timed out"));
            bRunning = false;
        }
        return;
    }
    if (ActivePawn != Pawn || bWaiting || !bStarted)
    {
        ReleaseFire();
        if (Brain) Brain->StopTree(EBTStopMode::Forced);
        if (!BeginPawn(Pawn))
        {
            Report(TEXT("load_bot_failed"), TEXT("native behavior tree could not start on PlayerController"));
            bRunning = false;
            return;
        }
    }
    const uint8 Team = FGenericTeamId::GetTeamIdentifier(Player()).GetId();
    if (Perception && Team != PerceptionTeam)
    {
        PerceptionTeam = Team;
        Perception->ForgetAll();
        Perception->RequestStimuliListenerUpdate();
    }
    if (bFirePressed && Now >= ReleaseFireAt) ReleaseFire();
    ObserveShot(Now);
    APawn* Enemy = Target();
    if (bFocus && Alive(Enemy))
    {
        const FRotator Aim = (Enemy->GetPawnViewLocation() - Pawn->GetPawnViewLocation()).Rotation();
        Player()->SetControlRotation(FMath::RInterpTo(Player()->GetControlRotation(), Aim, DeltaTime, 8.f));
    }
    if (Now >= NextMovementAt)
    {
        const FVector Position = Pawn->GetActorLocation();
        if (FVector::DistSquared(Position, PreviousPosition) >= FMath::Square(5.f))
            Report(TEXT("load_bot_movement"), FString::Printf(TEXT("distance=%.1f"), FVector::Dist(Position, PreviousPosition)));
        PreviousPosition = Position;
        NextMovementAt = Now + 1.0;
    }
}

bool ULyraTestAgentNativeBotComponent::Input(const FKey& Key, bool bPressed)
{
    APlayerController* PC = Player();
    if (!PC) return false;
    const FInputDeviceId Device = IPlatformInputDeviceMapper::Get().GetPrimaryInputDeviceForUser(PC->GetPlatformUserId());
    return PC->InputKey(FInputKeyEventArgs::CreateSimulated(Key,
        bPressed ? IE_Pressed : IE_Released, bPressed ? 1.f : 0.f, -1, Device));
}

void ULyraTestAgentNativeBotComponent::ReleaseFire()
{
    if (bFirePressed) Input(EKeys::LeftMouseButton, false);
    bFirePressed = false;
}

bool ULyraTestAgentNativeBotComponent::CanFight() const { return Alive(LocalPawn()) && WeaponItem(LocalPawn()); }
void ULyraTestAgentNativeBotComponent::SetCombatFocus(bool bEnabled) { bFocus = bEnabled; }

void ULyraTestAgentNativeBotComponent::Shoot()
{
    APawn* Pawn = LocalPawn();
    APawn* Enemy = Target();
    const double Now = FPlatformTime::Seconds();
    UpdateAmmo();
    if (Ammo(Pawn) == 0) { Reload(); return; }
    if (!CanFight() || !Alive(Enemy) || !Player()->LineOfSightTo(Enemy) || bFirePressed || Now < NextFireAt) return;
    const FVector AimDirection = (Enemy->GetPawnViewLocation() - Pawn->GetPawnViewLocation()).GetSafeNormal();
    const float Dot = FVector::DotProduct(Player()->GetControlRotation().Vector(), AimDirection);
    if (FVector::DistSquared(Pawn->GetActorLocation(), Enemy->GetActorLocation()) > FMath::Square(Config.MaximumFireDistance)
        || Dot < FMath::Cos(FMath::DegreesToRadians(Config.AimToleranceDegrees))) return;
    NextFireAt = Now + Config.FireIntervalSeconds;
    if (!Input(EKeys::LeftMouseButton, true))
    {
        Report(TEXT("load_bot_action_failed"), TEXT("native Shoot branch: player fire input rejected"));
        return;
    }
    bFirePressed = true;
    ReleaseFireAt = Now + Config.FireHoldSeconds;
    if (!bObserveShot)
    {
        AmmoBeforeShot = Ammo(Pawn);
        bObserveShot = AmmoBeforeShot != INDEX_NONE;
        ShotDeadline = Now + 2.5;
    }
    if (!bObserveDamage || ShotTarget != Enemy)
    {
        ShotTarget = Enemy;
        const auto* Health = ULyraHealthComponent::FindHealthComponent(Enemy);
        HealthBeforeShot = Health ? Health->GetHealth() : -1.f;
        bObserveDamage = HealthBeforeShot >= 0;
        bEliminationObserved = false;
        DamageDeadline = Now + Config.DamageObservationSeconds;
    }
    Report(TEXT("load_bot_fire_input"), GetNameSafe(Enemy));
}

void ULyraTestAgentNativeBotComponent::Reload()
{
    const double Now = FPlatformTime::Seconds();
    if (!CanFight() || Ammo(LocalPawn()) != 0 || Now < NextReloadAt) return;
    NextReloadAt = Now + 2.0;
    const bool Handled = Input(EKeys::R, true);
    Input(EKeys::R, false);
    if (Handled) Report(TEXT("load_bot_reload_input"), TEXT("native Reload branch"));
}

void ULyraTestAgentNativeBotComponent::UpdateAmmo()
{
    auto* Inventory = Player() ? Player()->FindComponentByClass<ULyraInventoryManagerComponent>() : nullptr;
    if (!Inventory || !Blackboard) return;
    int32 Total = 0;
    const FGameplayTag Magazine = FGameplayTag::RequestGameplayTag(TEXT("Lyra.ShooterGame.Weapon.MagazineAmmo"), false);
    const FGameplayTag Spare = FGameplayTag::RequestGameplayTag(TEXT("Lyra.ShooterGame.Weapon.SpareAmmo"), false);
    for (auto* Item : Inventory->GetAllItems())
        if (Item) Total += Item->GetStatTagStackCount(Magazine) + Item->GetStatTagStackCount(Spare);
    Blackboard->SetValueAsBool(TEXT("OutOfAmmo"), Total <= 0);
}

void ULyraTestAgentNativeBotComponent::ObserveShot(double Now)
{
    if (bObserveShot)
    {
        const int32 Current = Ammo(LocalPawn());
        if (Current != INDEX_NONE && Current < AmmoBeforeShot)
        {
            Report(TEXT("load_bot_shot_fired"), FString::Printf(TEXT("magazine_ammo=%d"), Current));
            bObserveShot = false;
        }
        else if (Now >= ShotDeadline) bObserveShot = false;
    }
    if (!bObserveDamage) return;
    APawn* Enemy = ShotTarget.Get();
    const auto* Health = Enemy ? ULyraHealthComponent::FindHealthComponent(Enemy) : nullptr;
    if (Health && Health->GetHealth() < HealthBeforeShot)
    {
        Report(TEXT("load_bot_target_damage_observed"), GetNameSafe(Enemy));
        HealthBeforeShot = Health->GetHealth();
    }
    if (Enemy && !Alive(Enemy) && !bEliminationObserved)
    {
        Report(TEXT("load_bot_target_elimination_observed"), GetNameSafe(Enemy));
        bEliminationObserved = true;
    }
    if (!Enemy || Now >= DamageDeadline) bObserveDamage = false;
}

void ULyraTestAgentNativeBotComponent::Report(const FString& Event, const FString& Detail)
{
    if (Sink) Sink(Event, Detail, ActionIndex++);
}

void ULyraTestAgentBotTargetContext::ProvideContext(FEnvQueryInstance& Query, FEnvQueryContextData& Data) const
{
    auto* Pawn = Cast<APawn>(Query.Owner.Get());
    auto* Controller = Pawn ? Pawn->GetController() : Cast<AController>(Query.Owner.Get());
    auto* BB = Controller ? Controller->FindComponentByClass<UBlackboardComponent>() : nullptr;
    auto* Enemy = BB ? Cast<AActor>(BB->GetValueAsObject(TEXT("TargetEnemy"))) : nullptr;
    if (Enemy) UEnvQueryItemType_Point::SetContextHelper(Data, Enemy->GetActorLocation());
}

void ULyraTestAgentBotListenerContext::ProvideContext(FEnvQueryInstance& Query, FEnvQueryContextData& Data) const
{
    auto* Pawn = Cast<APawn>(Query.Owner.Get());
    auto* Owner = Pawn ? Pawn->GetController() : Cast<AController>(Query.Owner.Get());
    auto* Driver = Owner ? Owner->FindComponentByClass<ULyraTestAgentNativeBotComponent>() : nullptr;
    if (Driver && Driver->GetPerceptionListener())
        UEnvQueryItemType_Actor::SetContextHelper(Data, Driver->GetPerceptionListener());
}

ALyraTestAgentPerceptionListener::ALyraTestAgentPerceptionListener()
{
    PrimaryActorTick.bCanEverTick = false;
    SetActorEnableCollision(false);
    SetActorHiddenInGame(true);
    SetReplicates(false);
    bAttachToPawn = true;
}

void ALyraTestAgentPerceptionListener::BindPlayer(APlayerController* PC)
{
    PlayerOwner = PC;
    // SetPawn sets only this endpoint's body reference. Possess/UnPossessed are never called.
    SetPawn(PC ? PC->GetPawn() : nullptr);
}

FGenericTeamId ALyraTestAgentPerceptionListener::GetGenericTeamId() const
{
    return FGenericTeamId::GetTeamIdentifier(PlayerOwner.Get());
}

ETeamAttitude::Type ALyraTestAgentPerceptionListener::GetTeamAttitudeTowards(const AActor& Other) const
{
    const auto* OtherPawn = Cast<APawn>(&Other);
    if (!OtherPawn) return ETeamAttitude::Neutral;
    // Native Lyra policy: same team is friendly, different team is hostile. Remote controllers
    // are not replicated to this client, so also resolve their replicated pawn team interface.
    const auto* Team = Cast<ILyraTeamAgentInterface>(OtherPawn->GetController());
    if (!Team) Team = Cast<ILyraTeamAgentInterface>(OtherPawn);
    if (!Team) return ETeamAttitude::Neutral;
    return Team->GetGenericTeamId() == GetGenericTeamId() ? ETeamAttitude::Friendly : ETeamAttitude::Hostile;
}

void ALyraTestAgentPerceptionListener::GetActorEyesViewPoint(FVector& Location, FRotator& Rotation) const
{
    if (PlayerOwner.IsValid()) PlayerOwner->GetActorEyesViewPoint(Location, Rotation);
    else Super::GetActorEyesViewPoint(Location, Rotation);
}

void ALyraTestAgentPerceptionListener::EndPlay(const EEndPlayReason::Type Reason)
{
    SetPawn(nullptr);
    Super::EndPlay(Reason);
}

const UAIPerceptionComponent* ULyraTestAgentNativeBotComponent::NativePerceptionTemplate()
{
    auto* Class = LoadClass<AController>(nullptr,
        TEXT("/ShooterCore/Bot/B_AI_Controller_LyraShooter.B_AI_Controller_LyraShooter_C"));
    if (!Class) return nullptr;
    if (const auto* Component = Class->GetDefaultObject<AController>()->FindComponentByClass<UAIPerceptionComponent>())
        return Component;
    auto* ActualClass = Cast<UBlueprintGeneratedClass>(Class);
    for (UClass* Current = Class; Current; Current = Current->GetSuperClass())
    {
        auto* Blueprint = Cast<UBlueprintGeneratedClass>(Current);
        if (!Blueprint || !Blueprint->SimpleConstructionScript) continue;
        for (USCS_Node* Node : Blueprint->SimpleConstructionScript->GetAllNodes())
            if (auto* Component = Cast<UAIPerceptionComponent>(Node->GetActualComponentTemplate(ActualClass)))
                return Component;
    }
    return nullptr;
}

UAIPerceptionComponent* ULyraTestAgentNativeBotComponent::CreateNativePerception(AActor* Owner, FString& Error)
{
    const auto* Template = NativePerceptionTemplate();
    if (!Owner || !Template)
    {
        Error = TEXT("native Lyra perception template unavailable; cook /ShooterCore/Bot");
        return nullptr;
    }
    // Copy configuration objects, not the component's controller references, delegates or runtime state.
    auto* Component = NewObject<UAIPerceptionComponent>(Owner, NAME_None, RF_Transient);
    int32 Count = 0;
    bool HasSight = false;
    for (auto It = Template->GetSensesConfigIterator(); It; ++It)
    {
        if (!*It) continue;
        auto* ConfigCopy = DuplicateObject<UAISenseConfig>(*It, Component);
        Component->ConfigureSense(*ConfigCopy);
        HasSight |= ConfigCopy->IsA<UAISenseConfig_Sight>();
        ++Count;
    }
    Component->SetDominantSense(Template->GetDominantSense());
    if (!HasSight || Count == 0)
    {
        Error = TEXT("native Lyra perception template has no sight configuration");
        Component->DestroyComponent();
        return nullptr;
    }
    return Component;
}

AActor* ULyraTestAgentNativeBotComponent::GetPerceptionListener() const { return PerceptionListener; }

bool ULyraTestAgentNativeBotComponent::BeginPerception(APawn* Pawn)
{
    SuspendPerception();
    if (!IsValid(PerceptionListener))
    {
        FActorSpawnParameters Params;
        Params.Owner = Player();
        Params.ObjectFlags |= RF_Transient;
        PerceptionListener = GetWorld()->SpawnActor<ALyraTestAgentPerceptionListener>(
            Pawn->GetActorLocation(), Pawn->GetActorRotation(), Params);
    }
    if (!PerceptionListener) return false;
    PerceptionListener->BindPlayer(Player());
    if (!Perception)
    {
        FString Error;
        Perception = CreateNativePerception(PerceptionListener, Error);
        if (!Perception) { Report(TEXT("load_bot_failed"), Error); return false; }
        Perception->OnTargetPerceptionUpdated.AddUniqueDynamic(this, &ThisClass::OnTargetPerception);
    }
    PerceptionListener->Perception = Perception;
    PerceptionTeam = FGenericTeamId::GetTeamIdentifier(Player()).GetId();
    Perception->RegisterComponent();
    Perception->RequestStimuliListenerUpdate();
    ObservedHealth = ULyraHealthComponent::FindHealthComponent(Pawn);
    if (ObservedHealth.IsValid())
        ObservedHealth->OnHealthChanged.AddUniqueDynamic(this, &ThisClass::OnHealthChanged);
    for (TActorIterator<APawn> It(GetWorld()); It; ++It) ObservePerceptionActor(*It);
    PerceptionActorSpawned = GetWorld()->AddOnActorSpawnedHandler(
        FOnActorSpawned::FDelegate::CreateUObject(this, &ThisClass::ObservePerceptionActor));
    return Perception->GetListenerId().IsValid();
}

void ULyraTestAgentNativeBotComponent::SuspendPerception()
{
    if (GetWorld() && PerceptionActorSpawned.IsValid()) GetWorld()->RemoveOnActorSpawnedHandler(PerceptionActorSpawned);
    PerceptionActorSpawned.Reset();
    for (auto Actor : ObservedTeamActors)
        if (auto* Team = Cast<ILyraTeamAgentInterface>(Actor.Get()))
            if (auto* Delegate = Team->GetOnTeamIndexChangedDelegate())
                Delegate->RemoveDynamic(this, &ThisClass::OnPerceptionTeamChanged);
    ObservedTeamActors.Reset();
    if (ObservedHealth.IsValid())
        ObservedHealth->OnHealthChanged.RemoveDynamic(this, &ThisClass::OnHealthChanged);
    ObservedHealth.Reset();
    if (Perception)
    {
        if (Perception->IsRegistered()) Perception->UnregisterComponent();
        Perception->ForgetAll();
    }
    if (PerceptionListener) PerceptionListener->BindPlayer(nullptr);
}

void ULyraTestAgentNativeBotComponent::ObservePerceptionActor(AActor* Actor)
{
    if (!IsValid(Actor) || !Actor->IsA<APawn>()) return;
    if (auto* Team = Cast<ILyraTeamAgentInterface>(Actor))
        if (auto* Delegate = Team->GetOnTeamIndexChangedDelegate())
        {
            Delegate->AddUniqueDynamic(this, &ThisClass::OnPerceptionTeamChanged);
            ObservedTeamActors.RemoveAllSwap([](const TWeakObjectPtr<AActor>& Item) { return !Item.IsValid(); });
            ObservedTeamActors.AddUnique(Actor);
        }
}

void ULyraTestAgentNativeBotComponent::OnPerceptionTeamChanged(UObject*, int32, int32)
{
    // A remote pawn's initial team can arrive after it became a sight source.
    // Rebuild native sight queries when that replicated team changes.
    if (Perception && Perception->IsRegistered())
    {
        Perception->ForgetAll();
        Perception->RequestStimuliListenerUpdate();
    }
}

void ULyraTestAgentNativeBotComponent::OnTargetPerception(AActor* Actor, FAIStimulus Stimulus)
{
    if (!bRunning) return;
    const auto Sense = UAIPerceptionSystem::GetSenseClassForStimulus(this, Stimulus);
    Report(Stimulus.WasSuccessfullySensed() ? TEXT("load_bot_perception_acquired") : TEXT("load_bot_perception_lost"),
        FString::Printf(TEXT("actor=%s; sense=%s"), *GetNameSafe(Actor), *GetNameSafe(Sense.Get())));
}

void ULyraTestAgentNativeBotComponent::OnHealthChanged(ULyraHealthComponent*, float OldValue, float NewValue, AActor* Instigator)
{
    // Lyra's OnRep_Health deliberately supplies a null instigator. Never infer an attacker from a health delta.
    if (OldValue > NewValue && IsValid(Instigator) && IsValid(PerceptionListener) && Perception && Perception->IsRegistered())
        UAISense_Damage::ReportDamageEvent(this, PerceptionListener, Instigator, OldValue - NewValue,
            Instigator->GetActorLocation(), LocalPawn() ? LocalPawn()->GetActorLocation() : FVector::ZeroVector);
}

ULyraTestAgentBotService::ULyraTestAgentBotService()
{
    INIT_SERVICE_NODE_NOTIFY_FLAGS();
    Interval = 0.1f;
    RandomDeviation = 0.f;
}

void ULyraTestAgentBotService::OnBecomeRelevant(UBehaviorTreeComponent& Owner, uint8* Memory)
{
    if (auto* Driver = Bot(Owner))
    {
        if (Operation == TEXT("Focus")) Driver->SetCombatFocus(true);
        else if (Operation == TEXT("ClearFocus")) Driver->SetCombatFocus(false);
        else if (Operation == TEXT("Reload")) Driver->Reload();
        else if (Operation == TEXT("Ammo")) Driver->UpdateAmmo();
    }
    Super::OnBecomeRelevant(Owner, Memory);
}

void ULyraTestAgentBotService::OnCeaseRelevant(UBehaviorTreeComponent& Owner, uint8* Memory)
{
    if (Operation == TEXT("Focus")) if (auto* Driver = Bot(Owner)) Driver->SetCombatFocus(false);
    Super::OnCeaseRelevant(Owner, Memory);
}

void ULyraTestAgentBotService::TickNode(UBehaviorTreeComponent& Owner, uint8* Memory, float Delta)
{
    if (auto* Driver = Bot(Owner))
    {
        if (Operation == TEXT("Shoot")) Driver->Shoot();
        else if (Operation == TEXT("Ammo")) Driver->UpdateAmmo();
        else if (Operation == TEXT("Reload")) Driver->Reload();
    }
    Super::TickNode(Owner, Memory, Delta);
}

ULyraTestAgentBotMoveTo::ULyraTestAgentBotMoveTo()
{
    bCreateNodeInstance = true;
    bNotifyTick = true;
}

EBTNodeResult::Type ULyraTestAgentBotMoveTo::ExecuteTask(UBehaviorTreeComponent& Owner, uint8*)
{
    auto* PC = Cast<APlayerController>(Owner.GetOwner());
    APawn* Pawn = PC ? PC->GetPawn() : nullptr;
    auto* BB = Owner.GetBlackboardComponent();
    if (!Pawn || !BB || !BB->IsVectorValueSet(BlackboardKey.SelectedKeyName)) return EBTNodeResult::Failed;
    Path = UNavigationSystemV1::FindPathToLocationSynchronously(PC, Pawn->GetActorLocation(),
        BB->GetValueAsVector(BlackboardKey.SelectedKeyName), Pawn);
    if (!Path || !Path->IsValid() || Path->IsPartial()) return EBTNodeResult::Failed;
    PointIndex = 1;
    LastPosition = Pawn->GetActorLocation();
    LastProgressAt = StartedAt = FPlatformTime::Seconds();
    return Path->PathPoints.Num() > 1 ? EBTNodeResult::InProgress : EBTNodeResult::Succeeded;
}

void ULyraTestAgentBotMoveTo::TickTask(UBehaviorTreeComponent& Owner, uint8*, float)
{
    auto* PC = Cast<APlayerController>(Owner.GetOwner());
    APawn* Pawn = PC ? PC->GetPawn() : nullptr;
    if (!Alive(Pawn) || !Path || !Path->IsValid()) { FinishLatentTask(Owner, EBTNodeResult::Failed); return; }
    const FVector Position = Pawn->GetActorLocation();
    while (PointIndex < Path->PathPoints.Num() && FVector::DistSquared2D(Position, Path->PathPoints[PointIndex]) < FMath::Square(65.f)) ++PointIndex;
    if (PointIndex >= Path->PathPoints.Num()) { FinishLatentTask(Owner, EBTNodeResult::Succeeded); return; }
    const double Now = FPlatformTime::Seconds();
    if (FVector::DistSquared(Position, LastPosition) > FMath::Square(15.f)) { LastPosition = Position; LastProgressAt = Now; }
    if (Now - LastProgressAt > 3.0 || Now - StartedAt > 30.0)
    {
        if (auto* Driver = Bot(Owner)) Driver->Report(TEXT("load_bot_navigation_blocked"), TEXT("native MoveTo replan: movement made no progress"));
        FinishLatentTask(Owner, EBTNodeResult::Failed);
        return;
    }
    Pawn->AddMovementInput((Path->PathPoints[PointIndex] - Position).GetSafeNormal2D(), 1.f);
}
