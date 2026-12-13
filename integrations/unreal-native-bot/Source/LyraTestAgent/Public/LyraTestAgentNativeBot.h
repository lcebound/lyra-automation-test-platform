#pragma once

#include "CoreMinimal.h"
#include "Components/ActorComponent.h"
#include "BehaviorTree/BTService.h"
#include "BehaviorTree/BTDecorator.h"
#include "BehaviorTree/Tasks/BTTask_BlackboardBase.h"
#include "EnvironmentQuery/EnvQueryContext.h"
#include "Perception/AIPerceptionTypes.h"
#include "Perception/AIPerceptionListenerInterface.h"
#include "GameFramework/Controller.h"
#include "GenericTeamAgentInterface.h"
#include "LyraTestAgentLoadBotController.h"
#include "LyraTestAgentNativeBot.generated.h"

class APlayerController;
class UBehaviorTree;
class UBehaviorTreeComponent;
class UBlackboardComponent;
class UNavigationPath;
class UAIPerceptionComponent;
class ULyraHealthComponent;
class ALyraTestAgentPerceptionListener;

/** Runs a private copy of Lyra's native shooter tree on the owning PlayerController. */
UCLASS(Transient)
class ULyraTestAgentNativeBotComponent : public UActorComponent
{
    GENERATED_BODY()
public:
    ULyraTestAgentNativeBotComponent();
    void Start(const FLyraTestAgentLoadBotConfig& InConfig, FLyraTestAgentLoadBotController::FEventSink InSink);
    void Stop();
    bool IsRunning() const { return bRunning; }
    bool BuildNativeTree(FString& Error);
    UBehaviorTree* GetAdaptedTree() const { return AdaptedTree; }
    void SetCombatFocus(bool bEnabled);
    void Shoot();
    void Reload();
    void UpdateAmmo();
    bool CanFight() const;
    void Report(const FString& Event, const FString& Detail = FString());
    virtual void TickComponent(float DeltaTime, ELevelTick TickType, FActorComponentTickFunction* ThisTickFunction) override;
    virtual void EndPlay(const EEndPlayReason::Type EndPlayReason) override;

    static UBehaviorTree* AdaptNativeTree(UObject* Outer, UBehaviorTree* Source, FString& Error);
    static const TCHAR* NativeTreePath();
    static const UAIPerceptionComponent* NativePerceptionTemplate();
    static UAIPerceptionComponent* CreateNativePerception(AActor* Owner, FString& Error);
    AActor* GetPerceptionListener() const;

private:
    friend class ULyraNativeBotValidationCommandlet;
    APlayerController* Player() const;
    APawn* LocalPawn() const;
    APawn* Target() const;
    bool BeginPawn(APawn* Pawn);
    bool Input(const FKey& Key, bool bPressed);
    void ReleaseFire();
    void ObserveShot(double Now);
    bool BeginPerception(APawn* Pawn);
    void SuspendPerception();
    void ObservePerceptionActor(AActor* Actor);
    UFUNCTION() void OnTargetPerception(AActor* Actor, FAIStimulus Stimulus);
    UFUNCTION() void OnPerceptionTeamChanged(UObject* Actor, int32 OldTeam, int32 NewTeam);
    UFUNCTION() void OnHealthChanged(ULyraHealthComponent* Health, float OldValue, float NewValue, AActor* Instigator);

    UPROPERTY(Transient) TObjectPtr<UBehaviorTree> AdaptedTree;
    UPROPERTY(Transient) TObjectPtr<UBehaviorTreeComponent> Brain;
    UPROPERTY(Transient) TObjectPtr<UBlackboardComponent> Blackboard;
    UPROPERTY(Transient) TObjectPtr<UAIPerceptionComponent> Perception;
    UPROPERTY(Transient) TObjectPtr<ALyraTestAgentPerceptionListener> PerceptionListener;
    TWeakObjectPtr<ULyraHealthComponent> ObservedHealth;
    TArray<TWeakObjectPtr<AActor>> ObservedTeamActors;
    FDelegateHandle PerceptionActorSpawned;
    uint8 PerceptionTeam = 255;
    TWeakObjectPtr<APawn> ActivePawn;
    TWeakObjectPtr<APawn> ShotTarget;
    FLyraTestAgentLoadBotConfig Config;
    FLyraTestAgentLoadBotController::FEventSink Sink;
    double StartedAt = 0, WaitingSince = 0, NextFireAt = 0, ReleaseFireAt = 0;
    double NextReloadAt = 0, NextMovementAt = 0, ShotDeadline = 0, DamageDeadline = 0;
    FVector PreviousPosition = FVector::ZeroVector;
    int32 ActionIndex = 0, AmmoBeforeShot = INDEX_NONE;
    float HealthBeforeShot = -1.f;
    bool bRunning = false, bStarted = false, bWaiting = false, bFocus = false;
    bool bFirePressed = false, bObserveShot = false, bObserveDamage = false, bEliminationObserved = false;
};

/** Replaces the native EQS context's GetAIController dependency. */
UCLASS()
class ULyraTestAgentBotTargetContext : public UEnvQueryContext
{
    GENERATED_BODY()
    virtual void ProvideContext(FEnvQueryInstance& QueryInstance, FEnvQueryContextData& ContextData) const override;
};

/** Resolves client sensing for the unchanged native generator. */
UCLASS()
class ULyraTestAgentBotListenerContext : public UEnvQueryContext
{
    GENERATED_BODY()
    virtual void ProvideContext(FEnvQueryInstance& QueryInstance, FEnvQueryContextData& ContextData) const override;
};

/** Local sensing endpoint. Never possesses a pawn or sends player/network commands. */
UCLASS(Transient, NotBlueprintable)
class ALyraTestAgentPerceptionListener : public AController, public IAIPerceptionListenerInterface, public IGenericTeamAgentInterface
{
    GENERATED_BODY()
public:
    ALyraTestAgentPerceptionListener();
    void BindPlayer(APlayerController* Player);
    virtual UAIPerceptionComponent* GetPerceptionComponent() override { return Perception; }
    virtual FGenericTeamId GetGenericTeamId() const override;
    virtual ETeamAttitude::Type GetTeamAttitudeTowards(const AActor& Other) const override;
    virtual void GetActorEyesViewPoint(FVector& Location, FRotator& Rotation) const override;
    virtual void EndPlay(const EEndPlayReason::Type Reason) override;
    UPROPERTY(Transient) TObjectPtr<UAIPerceptionComponent> Perception;
private:
    // AController::Destroyed calls UnPossess; this endpoint must never unpossess the real player.
    virtual void OnUnPossess() override { SetPawn(nullptr); }
    TWeakObjectPtr<APlayerController> PlayerOwner;
};

/** Keeps native tree branch placement; translates AI-only services to player actions. */
UCLASS()
class ULyraTestAgentBotService : public UBTService
{
    GENERATED_BODY()
public:
    ULyraTestAgentBotService();
    UPROPERTY() FName Operation;
protected:
    virtual void TickNode(UBehaviorTreeComponent& OwnerComp, uint8* NodeMemory, float DeltaSeconds) override;
    virtual void OnBecomeRelevant(UBehaviorTreeComponent& OwnerComp, uint8* NodeMemory) override;
    virtual void OnCeaseRelevant(UBehaviorTreeComponent& OwnerComp, uint8* NodeMemory) override;
};

/** Native MoveTo leaf adapted to client navigation and movement input. */
UCLASS()
class ULyraTestAgentBotMoveTo : public UBTTask_BlackboardBase
{
    GENERATED_BODY()
public:
    ULyraTestAgentBotMoveTo();
    void SetGoalKey(FName Key) { BlackboardKey.SelectedKeyName = Key; }
protected:
    virtual EBTNodeResult::Type ExecuteTask(UBehaviorTreeComponent& OwnerComp, uint8* NodeMemory) override;
    virtual void TickTask(UBehaviorTreeComponent& OwnerComp, uint8* NodeMemory, float DeltaSeconds) override;
private:
    UPROPERTY(Transient) TObjectPtr<UNavigationPath> Path;
    int32 PointIndex = 1;
    FVector LastPosition = FVector::ZeroVector;
    double LastProgressAt = 0, StartedAt = 0;
};
